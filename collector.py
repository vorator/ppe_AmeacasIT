"""Recolha de eventos exclusivamente com o Process Monitor (ProcMon)."""
import csv
import os
import re
import subprocess
import time
from datetime import datetime

PROCESSO_ALVO = "chrome.exe"      # processo por omissão (pode ser outro)
PROCMON_EXE = os.path.join("collector", "Procmon64.exe")
FICHEIRO_PMC = os.path.join("collector", "filtro.pmc")   # opcional
PASTA_TREINO = os.path.join("collector", "treino")
FICHEIRO_PML = os.path.join(PASTA_TREINO, "recolha_temp.pml")
FICHEIRO_CSV = os.path.join(PASTA_TREINO, "chamadas_temp.csv")

DURACAO_BLOCO_S = 15.0            # T: igual no treino e na monitorização

os.makedirs(PASTA_TREINO, exist_ok=True)

_HORA = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})(?:[.,](\d+))?\s*([AaPp])?")


def segundos_do_dia(texto):
    """Converte a coluna 'Time of Day' (formato 12h ou 24h) em segundos."""
    m = _HORA.search(texto)
    if not m:
        raise ValueError(f"Hora do ProcMon não reconhecida: {texto!r}")
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
    fracao = float("0." + m.group(4)) if m.group(4) else 0.0
    if m.group(5):
        h = h % 12 + (12 if m.group(5).lower() == "p" else 0)
    return h * 3600 + mi * 60 + s + fracao


def ler_bloco_csv(caminho, processo, inicio_s, duracao_s):
    """
    Devolve os eventos [(t, pid, operacao)] do processo-alvo com 0 <= t < duracao_s,
    sendo t relativo ao início do bloco. Eventos fora do intervalo (arranque e fecho
    do ProcMon) são rejeitados, para que T seja o mesmo em todos os blocos.
    Devolve None se a captura não tiver qualquer evento no intervalo (captura inválida).
    Um bloco válido sem eventos do alvo devolve [] (contagem zero).
    """
    eventos, total_sistema = [], 0
    alvo = processo.lower()
    with open(caminho, mode="r", encoding="utf-8-sig", errors="replace", newline="") as f:
        leitor = csv.DictReader(f)
        necessarias = {"Time of Day", "Process Name", "PID", "Operation"}
        if not leitor.fieldnames or not necessarias.issubset(leitor.fieldnames):
            raise ValueError(f"O CSV tem de conter as colunas {sorted(necessarias)}; "
                             f"tem {leitor.fieldnames}")
        for linha in leitor:
            t = (segundos_do_dia(linha["Time of Day"]) - inicio_s) % 86400.0  # trata a meia-noite
            if t >= duracao_s:
                continue
            total_sistema += 1
            if (linha["Process Name"] or "").lower() == alvo:
                eventos.append((t, int(linha["PID"]), linha["Operation"]))
    if total_sistema == 0:
        return None
    eventos.sort(key=lambda e: e[0])   # ordenação estável
    return eventos


def _procmon(*args, timeout=None):
    return subprocess.run([PROCMON_EXE, "/AcceptEula", "/Quiet", *args],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=timeout)


def capturar_bloco(stop_event, processo=PROCESSO_ALVO, duracao_s=DURACAO_BLOCO_S):
    """Captura um bloco de duracao_s segundos. Devolve um dict ou None (cancelado/falhou)."""
    for f in (FICHEIRO_PML, FICHEIRO_CSV):
        if os.path.exists(f):
            os.remove(f)

    comando = [PROCMON_EXE, "/AcceptEula", "/Quiet", "/Minimized"]
    if os.path.exists(FICHEIRO_PMC):
        comando += ["/LoadConfig", FICHEIRO_PMC]
    comando += ["/BackingFile", FICHEIRO_PML]

    captura = subprocess.Popen(comando, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    terminou = False
    try:
        _procmon("/WaitForIdle", timeout=60)      # só mede depois de o ProcMon estar pronto
        agora = datetime.now()
        t0 = time.perf_counter()
        inicio_s = (agora.hour * 3600 + agora.minute * 60 + agora.second
                    + agora.microsecond / 1e6)
        while time.perf_counter() - t0 < duracao_s + 0.5 and not stop_event.is_set():
            time.sleep(0.1)
        _procmon("/Terminate", timeout=120)
        captura.wait(timeout=120)                 # garante que o .pml foi fechado
        terminou = True
        if stop_event.is_set():
            return None
        _procmon("/Minimized", "/OpenLog", FICHEIRO_PML, "/SaveAs", FICHEIRO_CSV, timeout=600)
    except (subprocess.TimeoutExpired, OSError) as erro:
        print(f"[ERRO PROCMON] {erro}")
        return None
    finally:
        if not terminou:
            try:
                _procmon("/Terminate", timeout=60)
            except (subprocess.TimeoutExpired, OSError):
                pass

    if not os.path.exists(FICHEIRO_CSV):
        print("[ERRO PROCMON] O CSV não foi criado.")
        return None
    eventos = ler_bloco_csv(FICHEIRO_CSV, processo, inicio_s, duracao_s)
    if eventos is None:
        print("[AVISO PROCMON] Captura sem eventos no intervalo; bloco ignorado.")
        return None
    return {"inicio": agora.isoformat(timespec="seconds"), "duracao_s": duracao_s,
            "eventos": eventos}
