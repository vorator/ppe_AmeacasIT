import json
import math
import os
import random
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyArrowPatch

from estatistica import poisson_pmf
from main import PADRAO_ATAQUE, SEMENTE, atraso_detecao, estado_inicial, gerar_sequencia
from markov_model import surpresas_segmento

PASTA_TREINO = os.path.join("collector", "treino")
PASTA_GRAFICOS = os.path.join(PASTA_TREINO, "graficos")
FICHEIRO_POISSON = os.path.join(PASTA_TREINO, "modelo_poisson.json")
FICHEIRO_MARKOV = os.path.join(PASTA_TREINO, "modelo_markov.json")

ESTADOS = ["OPEN", "READ", "WRITE", "CLOSE", "NETWORK"]

os.makedirs(PASTA_GRAFICOS, exist_ok=True)


def carregar_modelos():
    if not os.path.exists(FICHEIRO_POISSON) or not os.path.exists(FICHEIRO_MARKOV):
        raise FileNotFoundError(
            "Modelos não encontrados em collector/treino/. Corre a Fase 1 no main.py primeiro."
        )
    with open(FICHEIRO_POISSON, "r", encoding="utf-8") as f:
        mod_poisson = json.load(f)
    with open(FICHEIRO_MARKOV, "r", encoding="utf-8") as f:
        mod_markov = json.load(f)
    return mod_poisson, mod_markov


# ==============================================================================
# GRÁFICO 1: POISSON (CAUDA EXATA) vs. DADOS OBSERVADOS
# ==============================================================================
def grafico_1_cauda_poisson(mod_poisson):
    grupos = mod_poisson["grupos"]
    duracao = mod_poisson["duracao_janela_s"]
    nomes = list(grupos.keys())
    n_grupos = len(nomes)

    ncols = 3
    nrows = math.ceil(n_grupos / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(15, 4.6 * nrows))
    axes = np.atleast_1d(axes).flatten()

    for idx, nome in enumerate(nomes):
        ax = axes[idx]
        dados = grupos[nome]
        mu = dados["mu"]
        k_alerta = dados["k_alerta"]
        obs = dados["contagens_treino"]

        # Intervalo que contém o corpo da distribuição, o limiar e os dados observados
        lo = max(0, min(int(mu - 4 * math.sqrt(mu)), min(obs)))
        hi = max(k_alerta + 4, max(obs) + 2)
        ks = np.arange(lo, hi + 1)
        pmf = [poisson_pmf(int(k), mu) * 100.0 for k in ks]
        cores = ["#2b6cb0" if k < k_alerta else "#e53e3e" for k in ks]
        ax.bar(ks, pmf, color=cores, width=0.9, alpha=0.55, label="Poisson(μ): P(K = k)")

        # Frequências observadas no treino, em classes com a densidade por unidade
        largura = max(1, math.ceil((hi - lo + 1) / 40))
        limites = np.arange(lo - 0.5, hi + largura + 0.5, largura)
        hist, _ = np.histogram(obs, bins=limites)
        ax.stairs(hist / len(obs) / largura * 100.0, limites[:len(hist) + 1],
                  color="#1a202c", linewidth=1.1, label="Observado (treino)")
        ax.axvline(k_alerta - 0.5, color="#c53030", linestyle="--", linewidth=1.6,
                   label=f"Alerta k ≥ {k_alerta}")
        ax.set_ylabel("Probabilidade por contagem [%]")
        ax.legend(loc="upper right", fontsize=7.5)
        ax.set_title(f"{nome} (μ = {mu:.2f} ev/{duracao:.0f}s)", fontweight="bold", fontsize=10.5)
        ax.set_xlabel("Nº de eventos (k) no bloco")
        ax.grid(axis="y", linestyle=":", alpha=0.6)

    # Oculta subplots vazios caso o nº de grupos não seja múltiplo de 3
    for idx in range(n_grupos, len(axes)):
        axes[idx].axis("off")

    plt.suptitle("Modelo Volumétrico — Poisson teórico vs. contagens observadas (α = 0.001)",
                 fontsize=13.5, fontweight="bold")
    plt.tight_layout()
    caminho = os.path.join(PASTA_GRAFICOS, "01_cauda_poisson.png")
    plt.savefig(caminho, dpi=180)
    plt.close()
    print(f"[OK] {caminho}")


# ==============================================================================
# GRÁFICO 2: HEATMAP DA MATRIZ DE TRANSIÇÃO DE MARKOV (5x5)
# ==============================================================================
def grafico_2_heatmap_markov(mod_markov):
    matriz = mod_markov["matriz"]
    P = np.array([[matriz[o][d] for d in ESTADOS] for o in ESTADOS])

    fig, ax = plt.subplots(figsize=(7.5, 6.2))
    im = ax.imshow(P, cmap="Blues", vmin=0.0, vmax=max(0.8, P.max()))

    ax.set_xticks(np.arange(len(ESTADOS)))
    ax.set_yticks(np.arange(len(ESTADOS)))
    ax.set_xticklabels(ESTADOS, fontweight="bold")
    ax.set_yticklabels(ESTADOS, fontweight="bold")
    ax.set_xlabel("Estado de Destino (t + 1)", fontsize=11, fontweight="bold")
    ax.set_ylabel("Estado de Origem (t)", fontsize=11, fontweight="bold")
    ax.set_title(f"Matriz de Transição de Markov — {mod_markov['processo']}", fontsize=12.5, fontweight="bold", pad=12)

    for i in range(len(ESTADOS)):
        for j in range(len(ESTADOS)):
            val = P[i, j]
            cor_texto = "white" if val > 0.4 else "#1a202c"
            ax.text(j, i, f"{val:.4f}\n({val*100:.1f}%)", ha="center", va="center", color=cor_texto, fontsize=9, fontweight="bold")

    cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label("Probabilidade de Transição P(i → j)", fontsize=10)

    plt.tight_layout()
    caminho = os.path.join(PASTA_GRAFICOS, "02_matriz_markov_heatmap.png")
    plt.savefig(caminho, dpi=180)
    plt.close()
    print(f"[OK] {caminho}")


# ==============================================================================
# GRÁFICO 3: CONVERGÊNCIA DE CHAPMAN-KOLMOGOROV (P^n -> pi)
# ==============================================================================
def grafico_3_chapman_kolmogorov(mod_markov):
    matriz = mod_markov["matriz"]
    P = np.array([[matriz[o][d] for d in ESTADOS] for o in ESTADOS])
    pi = mod_markov["distribuicao_estacionaria"]

    passos = np.arange(1, 21)
    idx_origem = ESTADOS.index("OPEN")
    evolucao = {e: [] for e in ESTADOS}

    Pn = P.copy()
    for n in passos:
        for j, e in enumerate(ESTADOS):
            evolucao[e].append(Pn[idx_origem, j])
        Pn = Pn @ P

    fig, ax = plt.subplots(figsize=(9.5, 5.2))
    cores = ["#3182ce", "#38a169", "#d69e2e", "#805ad5", "#e53e3e"]

    for e, cor in zip(ESTADOS, cores):
        ax.plot(passos, evolucao[e], marker="o", markersize=4, linewidth=2.0, color=cor, label=f"{e} (π={pi[e]:.3f})")
        ax.axhline(pi[e], color=cor, linestyle="--", linewidth=1.0, alpha=0.55)

    ax.set_title("Convergência de Chapman-Kolmogorov: Pⁿ[OPEN → Estado] → π", fontsize=12.5, fontweight="bold")
    ax.set_xlabel("Número de passos (n)")
    ax.set_ylabel("Probabilidade")
    ax.set_xticks(passos)
    ax.set_ylim(-0.02, max(0.55, max(pi.values()) + 0.1))
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="center right", frameon=True)

    plt.tight_layout()
    caminho = os.path.join(PASTA_GRAFICOS, "03_convergencia_chapman_kolmogorov.png")
    plt.savefig(caminho, dpi=180)
    plt.close()
    print(f"[OK] {caminho}")


# ==============================================================================
# GRÁFICO 4: SURPRESA MÉDIA (S) — TRÁFEGO NORMAL vs. ATAQUE INJETADO
# ==============================================================================
def grafico_4_surpresa_markov(mod_markov):
    rng = random.Random(SEMENTE)
    matriz = mod_markov["matriz"]
    pi = mod_markov["distribuicao_estacionaria"]
    w = mod_markov["tamanho_janela"]
    mu_s = mod_markov["mu_s"]
    s_alerta = mod_markov["s_alerta"]

    # Gera 400 estados normais + 200 de exfiltração + 200 normais
    e0 = estado_inicial(pi, rng)
    seq_normal_1 = [e0] + gerar_sequencia(matriz, 399, e0, rng)
    seq_normal_2 = gerar_sequencia(matriz, 200, PADRAO_ATAQUE[-1], rng)
    seq_total = seq_normal_1 + PADRAO_ATAQUE + seq_normal_2
    padrao_ataque = PADRAO_ATAQUE

    # Calcula Surpresa Média deslizante (a janela i termina no estado de índice i + W)
    surpresas = surpresas_segmento(matriz, seq_total, w)
    xs = [i + w for i in range(len(surpresas))]

    inicio_ataque = len(seq_normal_1)
    fim_ataque = inicio_ataque + len(padrao_ataque)

    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    ax.axvspan(inicio_ataque, fim_ataque, color="#fed7d7", alpha=0.55, label="Janela de Ataque Injetado (Exfiltração)")
    ax.plot(xs, surpresas, color="#2b6cb0", linewidth=2.0, label=f"Surpresa Média S (W={w})")
    ax.axhline(mu_s, color="#38a169", linestyle=":", linewidth=1.6, label=f"Média Normal μ_S = {mu_s:.2f}")
    ax.axhline(s_alerta, color="#e53e3e", linestyle="--", linewidth=2.0, label=f"Limiar Alerta S_alerta (μ+4σ) = {s_alerta:.2f}")

    # 1.º alerta, com a mesma contagem da Fase 3 (1 = primeiro estado de ataque)
    atraso, _ = atraso_detecao(matriz, seq_normal_1, w, s_alerta)
    if atraso is not None:
        x_det = inicio_ataque + atraso - 1
        detecao = (x_det, surpresas[x_det - w])
        ax.scatter([detecao[0]], [detecao[1]], color="#c53030", zorder=5, s=60)
        ax.annotate(
            f"1º alerta (atraso = {atraso} estados; 1 execução)",
            xy=detecao,
            xytext=(detecao[0] + 25, detecao[1] + 0.35),
            arrowprops=dict(arrowstyle="->", color="#c53030", lw=1.5),
            color="#c53030",
            fontweight="bold",
            fontsize=9.5,
        )

    ax.set_title("Deteção Comportamental de Markov — Evolução da Surpresa Média (S)", fontsize=12.5, fontweight="bold")
    ax.set_xlabel("Passo da Sequência de Eventos (t)")
    ax.set_ylabel("Surpresa Média S = -1/W Σ ln(p)")
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="upper right", fontsize=8.8)

    plt.tight_layout()
    caminho = os.path.join(PASTA_GRAFICOS, "04_surpresa_markov_ataque.png")
    plt.savefig(caminho, dpi=180)
    plt.close()
    print(f"[OK] {caminho}")


# ==============================================================================
# GRÁFICO 5: GRAFO DIRIGIDO DE TRANSIÇÃO DE ESTADOS (CADEIA DE MARKOV)
# ==============================================================================
def grafico_5_grafo_estados(mod_markov):
    matriz = mod_markov["matriz"]
    pi = mod_markov["distribuicao_estacionaria"]

    # Posição dos 5 estados num pentágono regular
    raio_layout = 2.6
    angulos = np.linspace(np.pi / 2, np.pi / 2 - 2 * np.pi, len(ESTADOS), endpoint=False)
    pos = {e: (raio_layout * np.cos(a), raio_layout * np.sin(a)) for e, a in zip(ESTADOS, angulos)}

    fig, ax = plt.subplots(figsize=(9.5, 8.5))
    ax.set_aspect("equal")
    ax.axis("off")

    raio_no = 0.56
    cores_nos = {
        "OPEN": "#ebf8ff",
        "READ": "#c6f6d5",
        "WRITE": "#fefcbf",
        "CLOSE": "#e9d8fd",
        "NETWORK": "#fed7d7",
    }
    bordas_nos = {
        "OPEN": "#2b6cb0",
        "READ": "#2f855a",
        "WRITE": "#b7791f",
        "CLOSE": "#6b46c1",
        "NETWORK": "#c53030",
    }

    # 1. Desenhar arestas entre estados diferentes
    for i, orig in enumerate(ESTADOS):
        for j, dest in enumerate(ESTADOS):
            p = matriz[orig][dest]
            if orig == dest:
                continue
            if p < 0.01:
                continue  # Oculta ligações < 1% para manter legibilidade

            x1, y1 = pos[orig]
            x2, y2 = pos[dest]

            # Espessura e opacidade proporcionais à probabilidade
            lw = 0.8 + 4.8 * p
            alpha = min(1.0, 0.28 + 1.2 * p)
            cor_seta = "#1a365d" if p >= 0.15 else "#718096"
            estilo = "-" if p >= 0.05 else "--"

            rad = 0.18
            seta = FancyArrowPatch(
                (x1, y1), (x2, y2),
                connectionstyle=f"arc3,rad={rad}",
                arrowstyle="-|>,head_length=8,head_width=4.5",
                shrinkA=34, shrinkB=34,
                linewidth=lw,
                linestyle=estilo,
                color=cor_seta,
                alpha=alpha,
                zorder=2,
            )
            ax.add_patch(seta)

            # Etiqueta da probabilidade apenas para transições >= 3%
            if p >= 0.03:
                mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                dx, dy = x2 - x1, y2 - y1
                dist = math.hypot(dx, dy)
                # Desloca a etiqueta perpendicularmente para acompanhar a curvatura da seta
                nx, ny = dy / dist, -dx / dist
                offset = 0.34 if abs(i - j) in (1, 4) else 0.42
                lx, ly = mx + nx * offset, my + ny * offset
                ax.text(
                    lx, ly, f"{p:.2f}",
                    fontsize=8.5,
                    fontweight="bold" if p >= 0.20 else "normal",
                    color="#1a202c" if p >= 0.15 else "#4a5568",
                    ha="center", va="center",
                    bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85),
                    zorder=4,
                )

    # 2. Desenhar self-loops (transições i -> i) no exterior de cada nó
    for orig in ESTADOS:
        p = matriz[orig][orig]
        if p < 0.01:
            continue
        x, y = pos[orig]
        ang = math.atan2(y, x)
        # Dois pontos na borda exterior do nó para formar o arco de retorno
        a1 = ang - 0.42
        a2 = ang + 0.42
        sx, sy = x + raio_no * np.cos(a1), y + raio_no * np.sin(a1)
        ex, ey = x + raio_no * np.cos(a2), y + raio_no * np.sin(a2)

        lw = 1.0 + 4.5 * p
        loop = FancyArrowPatch(
            (sx, sy), (ex, ey),
            connectionstyle="arc3,rad=2.2",
            arrowstyle="-|>,head_length=8,head_width=4.5",
            linewidth=lw,
            color=bordas_nos[orig],
            alpha=min(1.0, 0.45 + p),
            zorder=2,
        )
        ax.add_patch(loop)

        # Etiqueta do self-loop
        lx = x + (raio_no + 0.62) * np.cos(ang)
        ly = y + (raio_no + 0.62) * np.sin(ang)
        ax.text(
            lx, ly, f"{p:.2f}",
            fontsize=9,
            fontweight="bold",
            color=bordas_nos[orig],
            ha="center", va="center",
            bbox=dict(boxstyle="round,pad=0.18", fc="white", ec=bordas_nos[orig], lw=0.8, alpha=0.92),
            zorder=5,
        )

    # 3. Desenhar os nós (estados + vetor estacionário pi)
    for e in ESTADOS:
        x, y = pos[e]
        circ = Circle((x, y), raio_no, facecolor=cores_nos[e], edgecolor=bordas_nos[e], linewidth=2.5, zorder=3)
        ax.add_patch(circ)
        ax.text(
            x, y, f"{e}\n(π={pi[e]*100:.1f}%)",
            ha="center", va="center",
            fontsize=9.5, fontweight="bold", color="#1a202c",
            zorder=5,
        )

    ax.set_xlim(-4.3, 4.3)
    ax.set_ylim(-4.2, 4.3)
    ax.set_title(
        f"Grafo de Transição de Estados — Cadeia de Markov ({mod_markov['processo']})\n"
        "(Espessura proporcional a P(i → j); transições < 1% omitidas para legibilidade)",
        fontsize=12, fontweight="bold", pad=10,
    )

    plt.tight_layout()
    caminho = os.path.join(PASTA_GRAFICOS, "05_grafo_transicao_estados.png")
    plt.savefig(caminho, dpi=180)
    plt.close()
    print(f"[OK] {caminho}")


def main():
    mod_poisson, mod_markov = carregar_modelos()
    print(f"A gerar gráficos em '{PASTA_GRAFICOS}'...")
    grafico_1_cauda_poisson(mod_poisson)
    grafico_2_heatmap_markov(mod_markov)
    grafico_3_chapman_kolmogorov(mod_markov)
    grafico_4_surpresa_markov(mod_markov)
    grafico_5_grafo_estados(mod_markov)
    print("\n[CONCLUÍDO] Os 5 gráficos foram guardados com sucesso.")


if __name__ == "__main__":
    main()