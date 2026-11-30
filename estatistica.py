"""Funções matemáticas comuns (apenas biblioteca padrão)."""
import math
from bisect import bisect_left


def poisson_pmf(k, mu):
    """P(K = k), calculada em logaritmos para não haver underflow com mu elevado."""
    if mu <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(k * math.log(mu) - mu - math.lgamma(k + 1))


def _limite_superior(mu):
    return int(mu + 20.0 * math.sqrt(mu) + 40)


def poisson_cauda(k, mu):
    """P(K >= k). Soma diretamente a cauda direita (evita o cancelamento de 1 - CDF)."""
    if k <= 0:
        return 1.0
    if k <= mu:
        # Abaixo da média o complementar é numericamente estável
        inicio = max(0, int(mu - 20.0 * math.sqrt(mu) - 40))
        return max(0.0, 1.0 - math.fsum(poisson_pmf(j, mu) for j in range(inicio, k)))
    fim = max(_limite_superior(mu), k + 60)
    return math.fsum(poisson_pmf(j, mu) for j in range(k, fim + 1))


def poisson_limiar(mu, alpha):
    """Menor inteiro k tal que P(K >= k) < alpha, com K ~ Poisson(mu)."""
    k = _limite_superior(mu)
    cauda = poisson_cauda(k + 1, mu)
    # Desce a partir da cauda enquanto P(K >= k) < alpha
    while k >= 0:
        nova = cauda + poisson_pmf(k, mu)
        if nova >= alpha:
            return k + 1
        cauda = nova
        k -= 1
    return 0


class AmostradorPoisson:
    """Amostragem de Poisson(mu) por inversão da função de distribuição."""

    def __init__(self, mu):
        self.inicio = max(0, int(mu - 20.0 * math.sqrt(mu) - 40))
        acumulado, self.cdf = 0.0, []
        for k in range(self.inicio, _limite_superior(mu) + 1):
            acumulado += poisson_pmf(k, mu)
            self.cdf.append(acumulado)

    def amostra(self, rng):
        i = bisect_left(self.cdf, rng.random() * self.cdf[-1])
        return self.inicio + i


def gama_regularizada_superior(a, x):
    """Q(a, x) = Gamma(a, x) / Gamma(a)."""
    if x <= 0:
        return 1.0
    log_pref = -x + a * math.log(x) - math.lgamma(a)
    if x < a + 1.0:                      # série para P(a, x)
        termo = soma = 1.0 / a
        n = a
        for _ in range(100000):
            n += 1.0
            termo *= x / n
            soma += termo
            if abs(termo) < abs(soma) * 1e-15:
                break
        return min(1.0, max(0.0, 1.0 - soma * math.exp(log_pref)))
    tiny = 1e-300                        # fração contínua para Q(a, x)
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 100000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return min(1.0, max(0.0, math.exp(log_pref) * h))


def qui2_cauda(x, gl):
    """P(Chi2_gl >= x)."""
    return gama_regularizada_superior(gl / 2.0, x / 2.0)


def teste_dispersao(contagens):
    """
    Índice de dispersão: D = soma (k_i - media)^2 / media ~ Chi2(N-1) sob Poisson.
    Valor-p bilateral (deteta sobredispersão e subdispersão). Aproximação
    assintótica, fraca quando a média é muito baixa.
    """
    n = len(contagens)
    media = sum(contagens) / n if n else 0.0
    if n < 2 or media == 0:
        return None
    d = sum((k - media) ** 2 for k in contagens) / media
    superior = qui2_cauda(d, n - 1)
    return {
        'razao_variancia_media': d / (n - 1),
        'D': d,
        'gl': n - 1,
        'p_valor': min(1.0, 2.0 * min(superior, 1.0 - superior)),
        'media_baixa': media < 5,
    }


def teste_uniformidade_ks(posicoes):
    """
    Num processo de Poisson homogéneo, condicionando a N(T) = n, os instantes de
    chegada divididos por T são n amostras i.i.d. Uniforme(0, 1).
    Kolmogorov-Smirnov com valor-p assintótico. Junta todos os blocos.
    """
    n = len(posicoes)
    if n < 8:
        return None
    u = sorted(posicoes)
    d = max(max((i + 1) / n - x, x - i / n) for i, x in enumerate(u))
    lam = (math.sqrt(n) + 0.12 + 0.11 / math.sqrt(n)) * d
    if lam < 0.2:
        p = 1.0
    else:
        p = 2.0 * sum((-1) ** (j - 1) * math.exp(-2.0 * j * j * lam * lam) for j in range(1, 101))
    return {'n': n, 'D': d, 'p_valor': min(1.0, max(0.0, p))}
