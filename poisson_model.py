"""Vetor 2: contagem de chegadas por grupo, N(T) ~ Poisson(lambda * T)."""
import json
import os

from collector import PASTA_TREINO
from estatistica import (poisson_cauda, poisson_limiar, teste_dispersao,
                         teste_uniformidade_ks)

STATES = ['INIT', 'FILE_IO', 'PROC', 'NET_OUT', 'PRIV_EXEC', 'MEM_ALLOC']

# Mesmos 6 grupos, agora definidos por operações do ProcMon (correspondência exata).
# Cada operação pertence a um único grupo. Cada ocorrência é uma chegada.
# PROC, PRIV_EXEC e MEM_ALLOC são INDICADORES: o ProcMon não regista tempo de CPU
# nem alocações de memória.
OPERACOES_GRUPO = {
    'INIT': {'Process Create', 'Thread Create'},
    'FILE_IO': {'ReadFile', 'WriteFile'},
    'PROC': {'Load Image'},
    'NET_OUT': {'TCP Connect', 'TCP Send', 'UDP Send'},
    'PRIV_EXEC': {'RegSetValue', 'RegDeleteKey', 'RegDeleteValue',
                  'RegSetKeySecurity', 'SetSecurityFile'},
    'MEM_ALLOC': {'CreateFileMapping'},
}
_GRUPO_DE = {op: g for g, ops in OPERACOES_GRUPO.items() for op in ops}

ALPHA = 0.001        # P(K >= k_alerta) < ALPHA, por grupo e por bloco
PISO_MU = 1.0        # mínimo imposto ao limiar quando quase não há atividade
VERSAO = "procmon-v2"

FICHEIRO_MODELO = os.path.join(PASTA_TREINO, "modelo_poisson.json")


def extrair_chegadas(bloco):
    """{grupo: [instantes relativos ao início do bloco]}"""
    chegadas = {g: [] for g in STATES}
    for t, _pid, operacao in bloco['eventos']:
        grupo = _GRUPO_DE.get(operacao)
        if grupo:
            chegadas[grupo].append(t)
    return chegadas


def calcular_limiar_poisson(mu):
    """Cálculo exato para qualquer mu (sem aproximação Normal)."""
    return poisson_limiar(max(mu, PISO_MU), ALPHA)


def treinar_poisson(chegadas_treino, chegadas_teste, duracao_s):
    """
    Recebe listas de blocos (saída de extrair_chegadas) com a mesma duração T.
    Estimador de máxima verosimilhança: lambda = soma(k_i) / (N*T); mu = lambda*T.
    """
    n = len(chegadas_treino)
    if n < 2:
        raise ValueError("São necessários pelo menos 2 blocos de treino.")
    modelo = {'versao': VERSAO, 'duracao_janela_s': duracao_s, 'alpha': ALPHA,
              'blocos_treino': n, 'blocos_teste': len(chegadas_teste), 'grupos': {}}

    print(f"\n--- BASELINE POISSON (T={duracao_s:.0f}s, N={n} blocos, alpha={ALPHA}) ---")
    for g in STATES:
        contagens = [len(b[g]) for b in chegadas_treino]
        contagens_teste = [len(b[g]) for b in chegadas_teste]
        mu = sum(contagens) / n
        k_alerta = calcular_limiar_poisson(mu)
        dispersao = teste_dispersao(contagens)
        ks = teste_uniformidade_ks([t / duracao_s for b in chegadas_treino for t in b[g]])

        if dispersao is None or ks is None:
            ajuste = "dados insuficientes"
        elif dispersao['p_valor'] < 0.05 or ks['p_valor'] < 0.05:
            ajuste = "Poisson homogéneo rejeitado (5%)"
        else:
            ajuste = "não rejeitado (5%)"

        modelo['grupos'][g] = {
            'mu': mu,
            'lambda_por_s': mu / duracao_s,
            'k_alerta': k_alerta,
            'metodo': 'Exato',
            'piso_aplicado': mu < PISO_MU,
            'prob_cauda_teorica': poisson_cauda(k_alerta, max(mu, PISO_MU)),
            'contagens_treino': contagens,
            'contagens_teste': contagens_teste,
            'alarmes_teste': sum(k >= k_alerta for k in contagens_teste),
            'dispersao': dispersao,
            'uniformidade_ks': ks,
            'ajuste': ajuste,
        }
        razao = f"{dispersao['razao_variancia_media']:.2f}" if dispersao else "n/d"
        print(f"  {g:9s} | mu={mu:10.2f} | k>={k_alerta:6d} | Var/Média={razao:>8s} | "
              f"alarmes teste {modelo['grupos'][g]['alarmes_teste']}/{len(contagens_teste)} | {ajuste}")
    print("  Nota: 'não rejeitado' não prova que os dados são Poisson. Se for rejeitado,")
    print("  alpha NÃO pode ser apresentado como taxa de falsos alarmes.")
    return modelo


def carregar_modelo_poisson():
    if not os.path.exists(FICHEIRO_MODELO):
        return None
    with open(FICHEIRO_MODELO, 'r', encoding='utf-8') as f:
        modelo = json.load(f)
    if modelo.get('versao') != VERSAO:
        print("[AVISO] modelo_poisson.json é de uma versão antiga. Repete a Fase 1.")
        return None
    return modelo


def avaliar_poisson(modelo, bloco, on_alerta=None):
    """Teste de um bloco (blocos não se sobrepõem, por isso não é precisa histerese)."""
    chegadas = extrair_chegadas(bloco)
    contagens = {g: len(chegadas[g]) for g in STATES}
    for g in STATES:
        dados = modelo['grupos'][g]
        if contagens[g] >= dados['k_alerta']:
            msg = (f"[ALERTA POISSON] {g:9s} | k={contagens[g]} >= {dados['k_alerta']} "
                   f"(mu={dados['mu']:.2f}) | bloco {bloco['inicio']}")
            print(msg)
            if on_alerta:
                on_alerta(msg)
    return contagens
