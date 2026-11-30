"""Detetor híbrido de ameaças: Poisson + Cadeias de Markov sobre eventos do ProcMon."""
import csv
import gzip
import json
import os
import random
import statistics
import threading
import time
from datetime import datetime

from collector import DURACAO_BLOCO_S, PASTA_TREINO, PROCESSO_ALVO, capturar_bloco
from estatistica import AmostradorPoisson, poisson_cauda
import markov_model as mk
import poisson_model as pm

BLOCOS_TREINO_OMISSAO = 40            # 40 x 15 s = 10 min de captura (+ exportações)
FRACAO_TREINO, FRACAO_CALIBRACAO = 0.6, 0.2     # restantes 20%: teste
SEMENTE = 42
REPETICOES_MARKOV = 500
REPETICOES_POISSON = 100000

FICHEIRO_DADOS = os.path.join(PASTA_TREINO, "dados_treino.json.gz")
FICHEIRO_ALERTAS = os.path.join(PASTA_TREINO, "alertas_monitorizacao.log")
FICHEIRO_BLOCOS = os.path.join(PASTA_TREINO, "monitorizacao_blocos.csv")
PADRAO_ATAQUE = ['OPEN', 'READ', 'NETWORK', 'CLOSE'] * 50


def esperar_tecla_enter(stop_event):
    import msvcrt                      # só existe no Windows
    while not stop_event.is_set():
        if msvcrt.kbhit() and msvcrt.getwch() in ('\r', '\n'):
            print("\n[INFO] Enter detetado. A terminar com segurança...")
            stop_event.set()
            break
        time.sleep(0.1)


def _iniciar_teclado():
    stop_event = threading.Event()
    threading.Thread(target=esperar_tecla_enter, args=(stop_event,), daemon=True).start()
    return stop_event


def preparar_bloco(bloco):
    """Reduz um bloco ao que os dois modelos precisam (o mesmo bloco alimenta ambos)."""
    return {'inicio': bloco['inicio'], 'duracao_s': bloco['duracao_s'],
            'chegadas': pm.extrair_chegadas(bloco),
            'segmentos': mk.extrair_segmentos(bloco)}


def treinar_modelos(blocos, processo):
    """Divisão temporal por blocos: treino -> calibração -> teste."""
    n = len(blocos)
    a = int(n * FRACAO_TREINO)
    b = int(n * (FRACAO_TREINO + FRACAO_CALIBRACAO))
    seg = [x['segmentos'] for x in blocos]
    modelo_markov = mk.treinar_markov(seg[:a], seg[a:b], seg[b:], processo)
    # Poisson não tem passo de calibração: estima mu com treino+calibração.
    # O conjunto de teste é o mesmo nos dois modelos.
    ch = [x['chegadas'] for x in blocos]
    modelo_poisson = pm.treinar_poisson(ch[:b], ch[b:], blocos[0]['duracao_s'])
    modelo_poisson['processo'] = processo
    # Só grava depois de ambos terem sucesso (modelos sempre do mesmo conjunto)
    for caminho, modelo in ((mk.FICHEIRO_MODELO, modelo_markov),
                            (pm.FICHEIRO_MODELO, modelo_poisson)):
        with open(caminho, 'w', encoding='utf-8') as f:
            json.dump(modelo, f, indent=2)


def fase_1_treino():
    processo = input(f"Processo-alvo [{PROCESSO_ALVO}]: ").strip() or PROCESSO_ALVO
    texto = input(f"Número de blocos de {DURACAO_BLOCO_S:.0f}s [{BLOCOS_TREINO_OMISSAO}]: ").strip()
    try:
        n = int(texto) if texto else BLOCOS_TREINO_OMISSAO
    except ValueError:
        print("[ERRO] Número inválido.")
        return
    if n < 10:
        print("[ERRO] Usa pelo menos 10 blocos.")
        return

    print(f"\n[FASE 1] {n} blocos sobre {processo}. Usa a aplicação normalmente.")
    print("Prime [Enter] para cancelar...")
    stop_event = _iniciar_teclado()
    blocos, falhas = [], 0
    while len(blocos) < n and not stop_event.is_set():
        bloco = capturar_bloco(stop_event, processo)
        if bloco is None:
            if not stop_event.is_set():
                falhas += 1
                if falhas >= 3:
                    print("[ERRO] 3 capturas falhadas. Treino abortado.")
                    break
            continue
        falhas = 0
        blocos.append(preparar_bloco(bloco))
        print(f"  Bloco {len(blocos)}/{n}: {len(bloco['eventos'])} eventos de {processo}")
    cancelado = len(blocos) < n
    stop_event.set()
    if cancelado:
        print("[INFO] Treino incompleto; os modelos não foram alterados.")
        return

    with gzip.open(FICHEIRO_DADOS, 'wt', encoding='utf-8') as f:
        json.dump({'processo': processo, 'blocos': blocos}, f)
    try:
        treinar_modelos(blocos, processo)
        print("\n[OK] Modelos guardados em collector/treino/.")
    except ValueError as erro:
        print(f"[ERRO] {erro}")


def carregar_modelos():
    mod_p, mod_m = pm.carregar_modelo_poisson(), mk.carregar_modelo_markov()
    if not mod_p or not mod_m:
        print("\n[ERRO] Modelos inexistentes ou antigos. Executa a Fase 1.")
        return None, None
    return mod_p, mod_m


def fase_2_monitorizacao():
    mod_p, mod_m = carregar_modelos()
    if not mod_p:
        return
    processo, duracao = mod_m['processo'], mod_p['duracao_janela_s']
    print(f"\n[FASE 2] Monitorização de {processo} em blocos de {duracao:.0f}s.")
    print("Há pausas sem captura durante a exportação. Prime [Enter] para parar...\n")
    stop_event = _iniciar_teclado()

    def registar(linha):               # gravação imediata
        with open(FICHEIRO_ALERTAS, 'a', encoding='utf-8') as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {linha}\n")

    novo = not os.path.exists(FICHEIRO_BLOCOS)
    registar(f"INÍCIO DE SESSÃO ({processo})")
    with open(FICHEIRO_BLOCOS, 'a', newline='', encoding='utf-8') as f:
        escritor = csv.writer(f)
        if novo:
            escritor.writerow(['inicio_bloco', 'duracao_s', *pm.STATES, 'janelas_markov',
                               'janelas_anomalas', 'episodios', 's_max', 'pids_avaliados'])
        while not stop_event.is_set():
            bloco = capturar_bloco(stop_event, processo, duracao)
            if bloco is None:
                stop_event.wait(1.0)
                continue
            contagens = pm.avaliar_poisson(mod_p, bloco, registar)
            r = mk.avaliar_markov(mod_m, bloco, registar)
            escritor.writerow([bloco['inicio'], duracao, *[contagens[g] for g in pm.STATES],
                               r['janelas'], r['anomalas'], r['episodios'], r['s_max'],
                               r['pids_avaliados']])
            f.flush()
    registar("FIM DE SESSÃO")
    print(f"[OK] Registos em '{FICHEIRO_ALERTAS}' e '{FICHEIRO_BLOCOS}'.")


def gerar_sequencia(matriz, n, estado, rng):
    """n estados gerados pela cadeia, a seguir a 'estado' (que não é incluído)."""
    seq = []
    for _ in range(n):
        estado = rng.choices(mk.ESTADOS_MARKOV,
                             weights=[matriz[estado][d] for d in mk.ESTADOS_MARKOV])[0]
        seq.append(estado)
    return seq


def estado_inicial(pi, rng):
    return rng.choices(mk.ESTADOS_MARKOV, weights=[pi[e] for e in mk.ESTADOS_MARKOV])[0]


def atraso_detecao(matriz, normal, w, limiar):
    """
    Número de estados de ataque observados até ao 1.º alerta (1 = primeiro estado).
    'normal' são os estados anteriores ao ataque (pelo menos w).
    """
    seq = normal[-w:] + PADRAO_ATAQUE
    valores = mk.surpresas_segmento(matriz, seq, w)
    # valores[i] termina no índice i + w; o 1.º estado de ataque está no índice w
    atraso = next((i + 1 for i, s in enumerate(valores) if s >= limiar), None)
    return atraso, max(valores)


def simular_markov(mod_m, repeticoes=REPETICOES_MARKOV, semente=SEMENTE):
    rng = random.Random(semente)
    matriz, w, limiar = mod_m['matriz'], mod_m['tamanho_janela'], mod_m['s_alerta']
    pi = mod_m['distribuicao_estacionaria']
    janelas = alarmes = seqs_com_alarme = 0
    atrasos, picos = [], []
    for _ in range(repeticoes):
        e0 = estado_inicial(pi, rng)
        normal = [e0] + gerar_sequencia(matriz, 999, e0, rng)
        valores = mk.surpresas_segmento(matriz, normal, w)
        a = sum(s >= limiar for s in valores)
        janelas += len(valores)
        alarmes += a
        seqs_com_alarme += a > 0
        atraso, pico = atraso_detecao(matriz, normal, w, limiar)
        picos.append(pico)
        if atraso is not None:
            atrasos.append(atraso)
    return {'fa_janelas': alarmes / janelas, 'fa_sequencias': seqs_com_alarme / repeticoes,
            'taxa_detecao': len(atrasos) / repeticoes, 'atrasos': atrasos, 'picos': picos}


def simular_poisson(mod_p, repeticoes=REPETICOES_POISSON, semente=SEMENTE):
    rng = random.Random(semente)
    resultados = {}
    for g, d in mod_p['grupos'].items():
        mu, k = d['mu'], d['k_alerta']
        lam_dos = max(3.0 * mu, 15.0)
        normal, dos = AmostradorPoisson(mu), AmostradorPoisson(lam_dos)
        resultados[g] = {
            'k_alerta': k, 'lambda_dos': lam_dos,
            'fa_teorico': poisson_cauda(k, mu),
            'fa_simulado': sum(normal.amostra(rng) >= k for _ in range(repeticoes)) / repeticoes,
            'potencia_teorica': poisson_cauda(k, lam_dos),
            'potencia_simulada': sum(dos.amostra(rng) >= k for _ in range(repeticoes)) / repeticoes,
        }
    return resultados


def fase_3_simulacao():
    mod_p, mod_m = carregar_modelos()
    if not mod_p:
        return
    matriz, pi = mod_m['matriz'], mod_m['distribuicao_estacionaria']
    print(f"\n=== [FASE 3] ANÁLISE TEÓRICA & SIMULAÇÃO (semente={SEMENTE}) ===")
    print("\n1) DISTRIBUIÇÃO ESTACIONÁRIA (π) & CHAPMAN-KOLMOGOROV (P^n):")
    print("   π         :", " | ".join(f"{e}:{pi[e]:.4f}" for e in mk.ESTADOS_MARKOV))
    for n in (2, 5, 20, 30):
        pn = mk.calcular_chapman_kolmogorov(matriz, n)
        dif = max(abs(pn[o][d] - pi[d]) for o in pn for d in pn)
        print(f"   P^{n:<2d}[OPEN] :", " | ".join(f"{e}:{pn['OPEN'][e]:.4f}" for e in mk.ESTADOS_MARKOV),
              f"| max|P^n - π| (todas as linhas) = {dif:.2e}")

    r = simular_markov(mod_m)
    print(f"\n2) SIMULAÇÃO MARKOV ({REPETICOES_MARKOV} repetições, W={mod_m['tamanho_janela']}, "
          f"S_alerta={mod_m['s_alerta']:.4f}):")
    print(f"   Normal sintético: janelas em alarme {r['fa_janelas']:.4%} | "
          f"sequências com algum alarme {r['fa_sequencias']:.2%}")
    print("   (dados gerados pela própria P: NÃO mede os falsos alarmes reais)")
    print(f"   Exfiltração: taxa de deteção {r['taxa_detecao']:.2%} | "
          f"S_max médio {statistics.fmean(r['picos']):.4f}")
    if r['atrasos']:
        media = statistics.fmean(r['atrasos'])
        print(f"   Atraso até ao 1.º alerta: média {media:.1f} estados "
              f"({media / len(PADRAO_ATAQUE):.1%} do ataque) | min {min(r['atrasos'])} "
              f"| max {max(r['atrasos'])} (só execuções detetadas)")

    print(f"\n3) SIMULAÇÃO POISSON ({REPETICOES_POISSON} amostras por grupo):")
    for g, x in simular_poisson(mod_p).items():
        print(f"   {g:9s} k>={x['k_alerta']:6d} | FA teórico {x['fa_teorico']:.4%} / simulado "
              f"{x['fa_simulado']:.4%} | DoS lambda={x['lambda_dos']:.1f}: deteção teórica "
              f"{x['potencia_teorica']:.2%} / simulada {x['potencia_simulada']:.2%}")
    print("   Estes valores são válidos SE as contagens forem Poisson (ver 'ajuste' no modelo).")


def main():
    while True:
        print("\n=== DETETOR HÍBRIDO DE AMEAÇAS (POISSON + MARKOV) ===")
        print("1 - FASE 1: Treinar Modelos")
        print("2 - FASE 2: Monitorização Contínua por blocos (Enter para parar)")
        print("3 - FASE 3: Simulação & Injeção Estocástica de Ataques")
        print("x - Sair")
        opcao = input("Opção: ").strip().lower()
        if opcao == 'x':
            break
        acao = {'1': fase_1_treino, '2': fase_2_monitorizacao, '3': fase_3_simulacao}.get(opcao)
        if acao:
            acao()
        else:
            print("Opção inválida.")


if __name__ == "__main__":
    main()
