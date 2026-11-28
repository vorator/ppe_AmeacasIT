import csv
import json
import math
import os
import statistics
from collections import deque
from collector import FICHEIRO_CSV, PASTA_TREINO, PROCESSO_ALVO

ESTADOS_MARKOV = ['OPEN', 'READ', 'WRITE', 'CLOSE', 'NETWORK']
TAMANHO_JANELA = 100
LAPLACE_ALPHA = 1.0  # Add-one smoothing

FICHEIRO_MODELO = os.path.join(PASTA_TREINO, "modelo_markov.json")
FICHEIRO_MATRIZ_CSV = os.path.join(PASTA_TREINO, "matriz_markov.csv")


def mapear_estado(operacao):
    if "CreateFile" in operacao:
        return "OPEN"
    if "ReadFile" in operacao:
        return "READ"
    if "WriteFile" in operacao:
        return "WRITE"
    if "CloseFile" in operacao:
        return "CLOSE"
    if "TCP" in operacao or "UDP" in operacao:
        return "NETWORK"
    return None


def ler_sequencia_csv():
    sequencia = []
    if not os.path.exists(FICHEIRO_CSV):
        return sequencia

    with open(FICHEIRO_CSV, mode='r', encoding='utf-8', errors='ignore') as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 4:
                continue
            if row[1].lower() != PROCESSO_ALVO:
                continue
            estado = mapear_estado(row[3])
            if estado:
                sequencia.append(estado)
    return sequencia


def _multiplicar_matrizes(A, B):
    n = len(A)
    res = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            res[i][j] = sum(A[i][k] * B[k][j] for k in range(n))
    return res


def calcular_chapman_kolmogorov(matriz_dict, passos):
    """Calcula P^n (Chapman-Kolmogorov) a partir da matriz de transição."""
    P = [[matriz_dict[o][d] for d in ESTADOS_MARKOV] for o in ESTADOS_MARKOV]
    res = [row[:] for row in P]
    for _ in range(passos - 1):
        res = _multiplicar_matrizes(res, P)
    return {
        ESTADOS_MARKOV[i]: {ESTADOS_MARKOV[j]: res[i][j] for j in range(len(ESTADOS_MARKOV))}
        for i in range(len(ESTADOS_MARKOV))
    }


def calcular_distribuicao_estacionaria(matriz_dict, max_iter=100, tol=1e-9):
    """Calcula o vetor estacionário pi tal que pi * P = pi por iteração de potências."""
    n = len(ESTADOS_MARKOV)
    P = [[matriz_dict[o][d] for d in ESTADOS_MARKOV] for o in ESTADOS_MARKOV]
    pi = [1.0 / n] * n

    for _ in range(max_iter):
        novo_pi = [sum(pi[i] * P[i][j] for i in range(n)) for j in range(n)]
        if max(abs(novo_pi[j] - pi[j]) for j in range(n)) < tol:
            pi = novo_pi
            break
        pi = novo_pi

    return {ESTADOS_MARKOV[i]: pi[i] for i in range(n)}


def treinar_markov():
    sequencia = ler_sequencia_csv()
    if len(sequencia) < (TAMANHO_JANELA * 2):
        print(f"[AVISO MARKOV] Poucas transições recolhidas ({len(sequencia)}) para {PROCESSO_ALVO}.")
        return None

    corte = int(len(sequencia) * 0.70)
    seq_treino = sequencia[:corte]
    seq_validacao = sequencia[corte:]

    contagens = {
        orig: {dest: LAPLACE_ALPHA for dest in ESTADOS_MARKOV}
        for orig in ESTADOS_MARKOV
    }
    for i in range(len(seq_treino) - 1):
        contagens[seq_treino[i]][seq_treino[i + 1]] += 1.0

    matriz = {}
    for orig in ESTADOS_MARKOV:
        total = sum(contagens[orig].values())
        matriz[orig] = {dest: contagens[orig][dest] / total for dest in ESTADOS_MARKOV}

    with open(FICHEIRO_MATRIZ_CSV, mode='w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['Processo', 'Origem', 'Destino', 'Probabilidade'])
        for orig in ESTADOS_MARKOV:
            for dest in ESTADOS_MARKOV:
                writer.writerow([PROCESSO_ALVO, orig, dest, f"{matriz[orig][dest]:.6f}"])

    surpresas = []
    for i in range(len(seq_validacao) - TAMANHO_JANELA):
        soma_log = 0.0
        for j in range(i, i + TAMANHO_JANELA):
            p = matriz[seq_validacao[j]][seq_validacao[j + 1]]
            soma_log += -math.log(p)
        surpresas.append(soma_log / TAMANHO_JANELA)

    mu_s = statistics.mean(surpresas) if surpresas else 1.0
    sigma_s = statistics.stdev(surpresas) if len(surpresas) > 1 else 0.1
    s_alerta = mu_s + 4.0 * sigma_s
    pi_estacionaria = calcular_distribuicao_estacionaria(matriz)

    modelo = {
        'processo': PROCESSO_ALVO,
        'tamanho_janela': TAMANHO_JANELA,
        'mu_s': mu_s,
        'sigma_s': sigma_s,
        's_alerta': s_alerta,
        'distribuicao_estacionaria': pi_estacionaria,
        'matriz': matriz,
    }
    with open(FICHEIRO_MODELO, 'w', encoding='utf-8') as f:
        json.dump(modelo, f, indent=2)

    print("\n--- BASELINE MARKOV (Laplace + Split 70/30 + 4\u03C3) ---")
    print(f"  Transições: {len(sequencia)} | mu_S: {mu_s:.4f} | sigma_S: {sigma_s:.4f} | S_alerta: {s_alerta:.4f}")
    pi_str = " | ".join(f"{e}: {pi_estacionaria[e]*100:5.2f}%" for e in ESTADOS_MARKOV)
    print(f"  Vetor Estacionário (\u03C0): {pi_str}")
    return modelo


def carregar_modelo_markov():
    if not os.path.exists(FICHEIRO_MODELO):
        return None
    with open(FICHEIRO_MODELO, 'r', encoding='utf-8') as f:
        return json.load(f)


def avaliar_markov(modelo, ultimo_estado, janela_log, on_alerta=None):
    sequencia = ler_sequencia_csv()
    matriz = modelo['matriz']
    s_alerta = modelo['s_alerta']
    w = modelo['tamanho_janela']

    anomalias = 0
    s_max = 0.0

    for estado_atual in sequencia:
        if ultimo_estado is not None:
            p = matriz[ultimo_estado][estado_atual]
            janela_log.append(-math.log(p))
            if len(janela_log) > w:
                janela_log.popleft()

            if len(janela_log) == w:
                s_atual = sum(janela_log) / w
                if s_atual >= s_alerta:
                    anomalias += 1
                    if s_atual > s_max:
                        s_max = s_atual
                    janela_log.clear()
        ultimo_estado = estado_atual

    if anomalias > 0:
        msg = f"[ALERTA MARKOV ] {PROCESSO_ALVO:10s} | {anomalias} janela(s) anómala(s) | S_max={s_max:.4f} >= {s_alerta:.4f}"
        print(msg)
        if on_alerta:
            on_alerta(msg)

    return ultimo_estado