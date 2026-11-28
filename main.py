import os
import math
import msvcrt
import random
import threading
import time
from datetime import datetime
from collector import PASTA_TREINO, capturar_procmon
from collections import deque
from collector import capturar_procmon
from poisson_model import treinar_poisson, carregar_modelo_poisson, monitorizar_poisson
from markov_model import (
    ESTADOS_MARKOV,
    treinar_markov,
    carregar_modelo_markov,
    avaliar_markov,
    calcular_chapman_kolmogorov,
    calcular_distribuicao_estacionaria,
)

TEMPO_TREINO_S = 60.0
TEMPO_CICLO_MARKOV_S = 15.0
FICHEIRO_ALERTAS = os.path.join(PASTA_TREINO, "alertas_monitorizacao.log")

def esperar_tecla_enter(stop_event):
    while not stop_event.is_set():
        if msvcrt.kbhit():
            tecla = msvcrt.getwch()
            if tecla in ('\r', '\n'):
                print("\n[INFO] Enter detetado. A terminar com segurança...")
                stop_event.set()
                break
        time.sleep(0.1)


def fase_1_treino():
    stop_event = threading.Event()
    print(f"\n[FASE 1] Treino simultâneo ({TEMPO_TREINO_S:.0f}s) sobre chrome.exe.")
    print("Navega normalmente no Chrome. Prime [Enter] para cancelar...")

    t_teclado = threading.Thread(target=esperar_tecla_enter, args=(stop_event,), daemon=True)
    t_poisson = threading.Thread(target=treinar_poisson, args=(TEMPO_TREINO_S, stop_event))

    t_teclado.start()
    t_poisson.start()

    ok_procmon = capturar_procmon(TEMPO_TREINO_S, stop_event)
    t_poisson.join()
    stop_event.set()

    if ok_procmon:
        treinar_markov()
        print("\n[OK] Treino concluído e modelos guardados em collector/treino/.")


def fase_2_monitorizacao():
    mod_poisson = carregar_modelo_poisson()
    mod_markov = carregar_modelo_markov()

    if not mod_poisson or not mod_markov:
        print("\n[ERRO] Modelos inexistentes. Executa a Fase 1 primeiro.")
        return

    stop_event = threading.Event()
    alertas_sessao = []
    lock_alertas = threading.Lock()
    data_inicio = datetime.now()

    def registar_alerta(msg):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with lock_alertas:
            alertas_sessao.append(f"[{ts}] {msg}")

    print("\n[FASE 2] Monitorização simultânea ativa (Poisson + Markov).")
    print("Apenas alertas serão mostrados. Prime [Enter] para voltar ao menu...\n")

    t_teclado = threading.Thread(target=esperar_tecla_enter, args=(stop_event,), daemon=True)
    t_poisson = threading.Thread(
        target=monitorizar_poisson,
        args=(mod_poisson, stop_event, registar_alerta),
    )

    t_teclado.start()
    t_poisson.start()

    ultimo_estado = None
    janela_log = deque()

    while not stop_event.is_set():
        if capturar_procmon(TEMPO_CICLO_MARKOV_S, stop_event):
            if not stop_event.is_set():
                ultimo_estado = avaliar_markov(mod_markov, ultimo_estado, janela_log, registar_alerta)

    t_poisson.join()
    data_fim = datetime.now()

    # Gravação incremental (append) no final da monitorização
    with open(FICHEIRO_ALERTAS, mode='a', encoding='utf-8') as f:
        f.write("=" * 70 + "\n")
        f.write(f"SESSÃO DE MONITORIZAÇÃO\n")
        f.write(f"Início : {data_inicio.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Fim    : {data_fim.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Total  : {len(alertas_sessao)} anomalia(s) detetada(s)\n")
        f.write("-" * 70 + "\n")
        if alertas_sessao:
            for linha in alertas_sessao:
                f.write(linha + "\n")
        else:
            f.write("Nenhuma anomalia detetada.\n")
        f.write("\n")

    print(f"[OK] Registo da sessão guardado em '{FICHEIRO_ALERTAS}'.")


def _gerar_poisson(lam):
    """Gera uma amostra de Poisson(lam) (Knuth para lam<=30, Normal para lam>30)."""
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, int(round(random.gauss(lam, math.sqrt(lam)))))
    L = math.exp(-lam)
    k = 0
    p = 1.0
    while p > L:
        k += 1
        p *= random.random()
    return k - 1


def fase_3_simulacao():
    mod_poisson = carregar_modelo_poisson()
    mod_markov = carregar_modelo_markov()

    if not mod_poisson or not mod_markov:
        print("\n[ERRO] Modelos inexistentes. Executa a Fase 1 primeiro.")
        return

    matriz = mod_markov['matriz']
    s_alerta = mod_markov['s_alerta']
    w = mod_markov['tamanho_janela']
    pi = mod_markov.get('distribuicao_estacionaria') or calcular_distribuicao_estacionaria(matriz)

    print("\n=== [FASE 3] ANÁLISE TEÓRICA & SIMULAÇÃO DE ATAQUES ===")

    # 1. Distribuição Estacionária e Chapman-Kolmogorov
    print("\n1) DISTRIBUIÇÃO ESTACIONÁRIA (\u03C0) & CHAPMAN-KOLMOGOROV (P^n):")
    print("   \u03C0      :", " | ".join(f"{e}:{pi[e]:.4f}" for e in ESTADOS_MARKOV))
    for n in (2, 5, 20):
        pn = calcular_chapman_kolmogorov(matriz, n)
        linha_open = pn['OPEN']
        print(f"   P^{n:<2d}[OPEN]:", " | ".join(f"{e}:{linha_open[e]:.4f}" for e in ESTADOS_MARKOV))

    # 2. Simulação Markov: Sequência Normal + Injeção de Exfiltração
    print(f"\n2) SIMULAÇÃO MARKOV (W={w}, S_alerta={s_alerta:.4f}):")
    n_normal = 1000
    estado = random.choices(ESTADOS_MARKOV, weights=[pi[e] for e in ESTADOS_MARKOV])[0]
    seq_normal = [estado]
    for _ in range(n_normal - 1):
        probs = [matriz[estado][d] for d in ESTADOS_MARKOV]
        estado = random.choices(ESTADOS_MARKOV, weights=probs)[0]
        seq_normal.append(estado)

    # Avaliar Falsos Alarmes na sequência normal simulada
    falsos_alarmes = 0
    total_janelas = len(seq_normal) - w
    for i in range(total_janelas):
        s_val = sum(-math.log(matriz[seq_normal[j]][seq_normal[j + 1]]) for j in range(i, i + w)) / w
        if s_val >= s_alerta:
            falsos_alarmes += 1
    fa_pct = (falsos_alarmes / total_janelas) * 100 if total_janelas > 0 else 0.0
    print(f"   [Tráfego Normal Sintético] {n_normal} estados | Falsos Alarmes (FA%): {fa_pct:.2f}%")

    # Injetar padrão de exfiltração (OPEN -> READ -> NETWORK -> CLOSE repetido)
    padrao_ataque = ['OPEN', 'READ', 'NETWORK', 'CLOSE'] * 50  # 200 estados anómalos
    seq_combinada = seq_normal[-w:] + padrao_ataque
    primeiro_alerta = None
    s_pico = 0.0
    for i in range(len(padrao_ataque)):
        s_val = sum(-math.log(matriz[seq_combinada[j]][seq_combinada[j + 1]]) for j in range(i, i + w)) / w
        if s_val > s_pico:
            s_pico = s_val
        if s_val >= s_alerta and primeiro_alerta is None:
            primeiro_alerta = i + 1  # passos após início do ataque

    if primeiro_alerta is not None:
        mtfa_pct = (primeiro_alerta / len(padrao_ataque)) * 100
        print(f"   [Ataque Injetado: Exfiltração] DETETADO! | MTFA: {primeiro_alerta} passos ({mtfa_pct:.1f}%) | S_max={s_pico:.4f}")
    else:
        print(f"   [Ataque Injetado: Exfiltração] NÃO detetado | S_max={s_pico:.4f}")

    # 3. Simulação Poisson: Carga Normal vs. Pico DoS
    print("\n3) SIMULAÇÃO POISSON (Injeção de Pico Volumétrico DoS):")
    for grupo, dados in mod_poisson['grupos'].items():
        mu = dados['mu']
        k_alerta = dados['k_alerta']
        k_normal = _gerar_poisson(mu)
        # Simula um pico DoS de 3x a média normal (ou +15 eventos se mu=0)
        k_dos = _gerar_poisson(max(mu * 3.0, 15.0))
        status_norm = "ALERTA" if k_normal >= k_alerta else "Normal"
        status_dos = "DETETADO" if k_dos >= k_alerta else "Falhou"
        print(f"   {grupo:10s} | Limiar={k_alerta:4d} | Normal={k_normal:4d} ({status_norm:6s}) | DoS={k_dos:4d} ({status_dos})")


def main():
    while True:
        print("\n=== DETETOR HÍBRIDO DE AMEAÇAS (POISSON + MARKOV) ===")
        print(f"1 - FASE 1: Treinar Modelos ({TEMPO_TREINO_S:.0f}s)")
        print("2 - FASE 2: Monitorização Contínua (Enter para parar)")
        print("3 - FASE 3: Simulação & Injeção Estocástica de Ataques")
        print("x - Sair")
        opcao = input("Opção: ").strip().lower()

        if opcao == 'x':
            print("A terminar...")
            break
        elif opcao == '1':
            fase_1_treino()
        elif opcao == '2':
            fase_2_monitorizacao()
        elif opcao == '3':
            fase_3_simulacao()
        else:
            print("Opção inválida.")


if __name__ == "__main__":
    main()