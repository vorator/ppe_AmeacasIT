"""Vetor 1: Cadeia de Markov a tempo discreto (1.ª ordem) sobre 5 estados."""
import csv
import json
import math
import os
import statistics
from collections import Counter, defaultdict

from collector import PASTA_TREINO
from estatistica import qui2_cauda

ESTADOS_MARKOV = ['OPEN', 'READ', 'WRITE', 'CLOSE', 'NETWORK']
TAMANHO_JANELA = 100
LAPLACE_ALPHA = 1.0  # Add-one smoothing
FATOR_SIGMA = 4.0
MIN_JANELAS_CALIBRACAO = 30
VERSAO = "procmon-v2"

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


def extrair_segmentos(bloco):
    """
    Uma sequência por PID dentro de cada bloco. Nunca se cria uma transição entre
    processos diferentes nem através da pausa entre blocos.
    """
    segmentos = defaultdict(list)
    for _t, pid, operacao in bloco['eventos']:
        estado = mapear_estado(operacao)
        if estado:
            segmentos[pid].append(estado)
    return dict(segmentos)


def estimar_matriz(segmentos):
    contagens = {o: {d: 0 for d in ESTADOS_MARKOV} for o in ESTADOS_MARKOV}
    for seq in segmentos:
        for origem, destino in zip(seq, seq[1:]):
            contagens[origem][destino] += 1
    matriz = {}
    for o in ESTADOS_MARKOV:
        total = sum(contagens[o].values()) + LAPLACE_ALPHA * len(ESTADOS_MARKOV)
        matriz[o] = {d: (contagens[o][d] + LAPLACE_ALPHA) / total for d in ESTADOS_MARKOV}
    return matriz, contagens


def surpresas_segmento(matriz, seq, w):
    """
    S de todas as janelas deslizantes de w transições (usada na calibração, no teste,
    na monitorização e na simulação). O elemento i corresponde à janela que termina
    no estado de índice i + w.
    """
    logs = [-math.log(matriz[a][b]) for a, b in zip(seq, seq[1:])]
    if len(logs) < w:
        return []
    soma = math.fsum(logs[:w])
    resultado = [soma / w]
    for i in range(w, len(logs)):
        soma += logs[i] - logs[i - w]
        resultado.append(soma / w)
    return resultado


def contar_episodios(valores, limiar):
    """Um episódio começa quando S passa de baixo para >= limiar."""
    episodios, ativo = 0, False
    for s in valores:
        if s >= limiar and not ativo:
            episodios += 1
        ativo = s >= limiar
    return episodios


def _multiplicar_matrizes(A, B):
    n = len(A)
    return [[sum(A[i][k] * B[k][j] for k in range(n)) for j in range(n)] for i in range(n)]


def calcular_chapman_kolmogorov(matriz_dict, passos):
    """Calcula P^n (Chapman-Kolmogorov) a partir da matriz de transição."""
    P = [[matriz_dict[o][d] for d in ESTADOS_MARKOV] for o in ESTADOS_MARKOV]
    res = [row[:] for row in P]
    for _ in range(passos - 1):
        res = _multiplicar_matrizes(res, P)
    return {o: {d: res[i][j] for j, d in enumerate(ESTADOS_MARKOV)}
            for i, o in enumerate(ESTADOS_MARKOV)}


def calcular_distribuicao_estacionaria(matriz_dict):
    """Resolve pi (P - I) = 0 com soma(pi) = 1 (eliminação de Gauss com pivotagem)."""
    n = len(ESTADOS_MARKOV)
    A = [[matriz_dict[ESTADOS_MARKOV[i]][ESTADOS_MARKOV[j]] - (1.0 if i == j else 0.0)
          for i in range(n)] + [0.0] for j in range(n)]
    A[-1] = [1.0] * n + [1.0]           # substitui uma equação redundante
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(A[r][c]))
        A[c], A[piv] = A[piv], A[c]
        for r in range(n):
            if r != c:
                f = A[r][c] / A[c][c]
                A[r] = [x - f * y for x, y in zip(A[r], A[c])]
    return {e: A[i][n] / A[i][i] for i, e in enumerate(ESTADOS_MARKOV)}


def teste_ordem_markov(segmentos):
    """
    Razão de verosimilhanças: H0 = 1.ª ordem contra H1 = 2.ª ordem.
    G2 = 2 * soma n_ijk ln[ (n_ijk / n_ij.) / (n_.jk / n_.j.) ]
    G2 / (2n) é a dimensão do efeito (nats por transição): com amostras enormes,
    o valor-p rejeita mesmo desvios pequenos.
    """
    n3 = Counter()
    for s in segmentos:
        n3.update(zip(s, s[1:], s[2:]))
    total = sum(n3.values())
    if total == 0:
        return None
    n_ij, n_jk, n_j = Counter(), Counter(), Counter()
    for (i, j, k), c in n3.items():
        n_ij[i, j] += c
        n_jk[j, k] += c
        n_j[j] += c
    g2 = 2.0 * sum(c * math.log((c / n_ij[i, j]) / (n_jk[j, k] / n_j[j]))
                   for (i, j, k), c in n3.items())
    gl = 0
    for j in n_j:
        linhas = sum(1 for (_i, jj) in n_ij if jj == j)
        colunas = sum(1 for (jj, _k) in n_jk if jj == j)
        gl += (linhas - 1) * (colunas - 1)
    return {'G2': g2, 'gl': gl, 'n': total,
            'p_valor': qui2_cauda(max(g2, 0.0), gl) if gl > 0 else None,
            'efeito_nats_por_transicao': g2 / (2.0 * total)}


def treinar_markov(blocos_treino, blocos_calibracao, blocos_teste, processo):
    """Cada argumento é uma lista de blocos; cada bloco é {pid: [estados]}."""
    def achatar(blocos):
        return [seq for b in blocos for seq in b.values()]

    treino = achatar(blocos_treino)
    calibracao = achatar(blocos_calibracao)
    teste = achatar(blocos_teste)

    matriz, contagens = estimar_matriz(treino)
    n_transicoes = sum(sum(l.values()) for l in contagens.values())
    if n_transicoes < 1000:
        raise ValueError(f"Poucas transições de treino ({n_transicoes}).")

    s_cal = [s for seq in calibracao for s in surpresas_segmento(matriz, seq, TAMANHO_JANELA)]
    if len(s_cal) < MIN_JANELAS_CALIBRACAO:
        raise ValueError(f"Só há {len(s_cal)} janelas de calibração. Recolhe mais blocos.")
    mu_s = statistics.fmean(s_cal)
    sigma_s = statistics.stdev(s_cal)
    s_alerta = mu_s + FATOR_SIGMA * sigma_s

    por_seq = [surpresas_segmento(matriz, seq, TAMANHO_JANELA) for seq in teste]
    s_teste = [s for v in por_seq for s in v]

    def cobertura(segs):
        total = sum(max(len(s) - 1, 0) for s in segs)
        avaliadas = sum(len(s) - 1 for s in segs if len(s) - 1 >= TAMANHO_JANELA)
        return avaliadas / total if total else 0.0

    modelo = {
        'versao': VERSAO,
        'processo': processo,
        'tamanho_janela': TAMANHO_JANELA,
        'mu_s': mu_s,
        'sigma_s': sigma_s,
        's_alerta': s_alerta,
        'transicoes_treino': n_transicoes,
        'contagens': contagens,
        'janelas_calibracao': len(s_cal),
        'excedencias_calibracao': sum(s >= s_alerta for s in s_cal),
        'janelas_teste': len(s_teste),
        'excedencias_teste': sum(s >= s_alerta for s in s_teste),
        'episodios_teste': sum(contar_episodios(v, s_alerta) for v in por_seq),
        'cobertura_treino': cobertura(treino),
        'cobertura_calibracao': cobertura(calibracao),
        'cobertura_teste': cobertura(teste),
        'teste_ordem': teste_ordem_markov(treino),
        'distribuicao_estacionaria': calcular_distribuicao_estacionaria(matriz),
        'matriz': matriz,
    }

    with open(FICHEIRO_MATRIZ_CSV, mode='w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['Processo', 'Origem', 'Destino', 'Contagem', 'Probabilidade'])
        for o in ESTADOS_MARKOV:
            for d in ESTADOS_MARKOV:
                writer.writerow([processo, o, d, contagens[o][d], f"{matriz[o][d]:.6f}"])

    print("\n--- BASELINE MARKOV (Laplace | treino/calibração/teste | 4σ) ---")
    print(f"  Transições de treino: {n_transicoes} | mu_S={mu_s:.4f} | sigma_S={sigma_s:.4f} "
          f"| S_alerta={s_alerta:.4f}")
    if s_teste:
        print(f"  Teste: {modelo['excedencias_teste']}/{len(s_teste)} janelas acima do limiar "
              f"({modelo['episodios_teste']} episódios)")
    else:
        print("  [AVISO] Sem janelas de teste.")
    print(f"  Cobertura (transições em sequências >= W): treino {modelo['cobertura_treino']:.1%} "
          f"| calibração {modelo['cobertura_calibracao']:.1%} | teste {modelo['cobertura_teste']:.1%}")
    o = modelo['teste_ordem']
    if o and o['p_valor'] is not None:
        print(f"  Ordem 1 vs 2: G2={o['G2']:.1f} (gl={o['gl']}), p={o['p_valor']:.3g}, "
              f"efeito={o['efeito_nats_por_transicao']:.4f} nats/transição")
    return modelo


def carregar_modelo_markov():
    if not os.path.exists(FICHEIRO_MODELO):
        return None
    with open(FICHEIRO_MODELO, 'r', encoding='utf-8') as f:
        modelo = json.load(f)
    if modelo.get('versao') != VERSAO:
        print("[AVISO] modelo_markov.json é de uma versão antiga. Repete a Fase 1.")
        return None
    return modelo


def avaliar_markov(modelo, bloco, on_alerta=None):
    """Avalia um bloco com as mesmas janelas usadas na calibração."""
    matriz, w, limiar = modelo['matriz'], modelo['tamanho_janela'], modelo['s_alerta']
    resumo = {'janelas': 0, 'anomalas': 0, 'episodios': 0, 's_max': None, 'pids_avaliados': 0}
    for pid, seq in extrair_segmentos(bloco).items():
        valores = surpresas_segmento(matriz, seq, w)
        if not valores:
            continue
        pico = max(valores)
        anomalas = sum(s >= limiar for s in valores)
        episodios = contar_episodios(valores, limiar)
        resumo['pids_avaliados'] += 1
        resumo['janelas'] += len(valores)
        resumo['anomalas'] += anomalas
        resumo['episodios'] += episodios
        resumo['s_max'] = pico if resumo['s_max'] is None else max(resumo['s_max'], pico)
        if anomalas:
            msg = (f"[ALERTA MARKOV ] {modelo['processo']} PID={pid} | {episodios} episódio(s), "
                   f"{anomalas} janela(s) | S_max={pico:.4f} >= {limiar:.4f} | bloco {bloco['inicio']}")
            print(msg)
            if on_alerta:
                on_alerta(msg)
    return resumo
