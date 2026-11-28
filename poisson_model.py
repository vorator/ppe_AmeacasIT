import csv
import json
import math
import os
import time
from collections import deque
from collector import PASTA_TREINO, ler_contadores_chrome

STATES = ['INIT', 'FILE_IO', 'PROC', 'NET_OUT', 'PRIV_EXEC', 'MEM_ALLOC']
STATE_IDX = {s: i for i, s in enumerate(STATES)}

INTERVALO_LEITURA = 0.5   # 50 Hz (respeita resolução do relógio do Windows)
ALPHA = 0.001             # Nível de significância (0.1%)
Z_ALPHA = 3.0902          # Z-score unilateral para alpha = 0.001
PISO_MU = 1.0             # Evita mu = 0 em categorias sem atividade no treino

FICHEIRO_MODELO = os.path.join(PASTA_TREINO, "modelo_poisson.json")
FICHEIRO_LOG = os.path.join(PASTA_TREINO, "norma_poisson.csv")


def calcular_limiar_poisson(mu):
    """Calcula k_alerta tal que P(K >= k_alerta) < ALPHA."""
    mu_efetivo = max(mu, PISO_MU)
    if mu_efetivo >= 20.0:
        return math.ceil(mu_efetivo + Z_ALPHA * math.sqrt(mu_efetivo))

    # Cauda exata de Poisson sem bibliotecas externas
    p = math.exp(-mu_efetivo)
    cdf = p
    k = 0
    while (1.0 - cdf) >= ALPHA:
        k += 1
        p *= mu_efetivo / k
        cdf += p
    return k + 1


def detetar_eventos(anterior, atual):
    delta_pids = abs(atual['pids'] - anterior['pids'])
    delta_io = atual['io_ops'] - anterior['io_ops']
    delta_net = atual['net_pkts'] - anterior['net_pkts']
    delta_user = atual['cpu_user'] - anterior['cpu_user']
    delta_sys = atual['cpu_sys'] - anterior['cpu_sys']
    delta_ctx = atual['ctx_switches'] - anterior['ctx_switches']
    delta_mem = atual['mem_used'] - anterior['mem_used']

    eventos = []
    if delta_pids > 0 or delta_ctx > 500:
        eventos.append('INIT')
    if delta_io > 0:
        eventos.append('FILE_IO')
    if delta_user > 0:
        eventos.append('PROC')
    if delta_sys > delta_user and delta_sys > 0:
        eventos.append('PRIV_EXEC')
    if delta_net > 0:
        eventos.append('NET_OUT')
    if delta_mem > 1048576:  # > 1 MB
        eventos.append('MEM_ALLOC')

    return eventos, (delta_io, delta_net, delta_ctx, delta_mem)


def treinar_poisson(duracao_s, stop_event):
    anterior = ler_contadores_chrome()
    t_inicio = anterior['tempo']
    t_ultimo = t_inicio

    contagens = {s: 0 for s in STATES}
    registos = []
    id_ciclo = 0

    while (time.perf_counter() - t_inicio) < duracao_s and not stop_event.is_set():
        t_ciclo = time.perf_counter()
        atual = ler_contadores_chrome()
        agora = atual['tempo']

        eventos, (d_io, d_net, d_ctx, d_mem) = detetar_eventos(anterior, atual)
        if eventos:
            id_ciclo += 1
            inter_arrival = agora - t_ultimo
            t_ultimo = agora
            for s in eventos:
                contagens[s] += 1
                registos.append([
                    id_ciclo, round(agora - t_inicio, 6), round(inter_arrival, 6),
                    d_io, d_net, d_ctx, d_mem, s, STATE_IDX[s]
                ])
        anterior = atual

        atraso = INTERVALO_LEITURA - (time.perf_counter() - t_ciclo)
        if atraso > 0:
            time.sleep(atraso)

    if stop_event.is_set():
        return None

    with open(FICHEIRO_LOG, mode='w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow([
            'cycle_id', 'timestamp_s', 'inter_arrival_s',
            'delta_disk_ops', 'delta_net_pkts', 'delta_ctx_switches',
            'delta_mem_bytes', 'syscall_family', 'state_id'
        ])
        writer.writerows(registos)

    modelo = {'duracao_janela_s': duracao_s, 'grupos': {}}
    print("\n--- BASELINE POISSON (alpha = 0.001) ---")
    for s in STATES:
        mu = contagens[s]
        k_alerta = calcular_limiar_poisson(mu)
        metodo = "Normal" if mu >= 20 else "Exato"
        modelo['grupos'][s] = {'mu': mu, 'k_alerta': k_alerta, 'metodo': metodo}
        print(f"  {s:10s} | mu: {mu:5d} ev/{duracao_s:.0f}s | Alerta >= {k_alerta:5d} ({metodo})")

    with open(FICHEIRO_MODELO, 'w', encoding='utf-8') as f:
        json.dump(modelo, f, indent=2)
    return modelo


def carregar_modelo_poisson():
    if not os.path.exists(FICHEIRO_MODELO):
        return None
    with open(FICHEIRO_MODELO, 'r', encoding='utf-8') as f:
        return json.load(f)


def monitorizar_poisson(modelo, stop_event, on_alerta=None):
    duracao_janela = modelo['duracao_janela_s']
    grupos = modelo['grupos']
    janelas = {s: deque() for s in STATES}
    em_alerta = {s: False for s in STATES}

    anterior = ler_contadores_chrome()
    while not stop_event.is_set():
        t_ciclo = time.perf_counter()
        atual = ler_contadores_chrome()
        agora = atual['tempo']

        eventos, _ = detetar_eventos(anterior, atual)
        for s in eventos:
            janelas[s].append(agora)

        limite = agora - duracao_janela
        for s in STATES:
            while janelas[s] and janelas[s][0] < limite:
                janelas[s].popleft()

            k_atual = len(janelas[s])
            k_alerta = grupos[s]['k_alerta']

            if k_atual >= k_alerta and not em_alerta[s]:
                em_alerta[s] = True
                msg = f"[ALERTA POISSON] {s:10s} | k={k_atual} >= {k_alerta} (mu={grupos[s]['mu']})"
                print(msg)
                if on_alerta:
                    on_alerta(msg)
            elif k_atual < k_alerta * 0.8:
                em_alerta[s] = False

        anterior = atual

        atraso = INTERVALO_LEITURA - (time.perf_counter() - t_ciclo)
        if atraso > 0:
            time.sleep(atraso)