import os
import subprocess
import time
import psutil

PROCESSO_ALVO = "chrome.exe"
PROCMON_EXE = os.path.join("collector", "Procmon64.exe")
PASTA_TREINO = os.path.join("collector", "treino")
FICHEIRO_PML = os.path.join(PASTA_TREINO, "recolha_temp.pml")
FICHEIRO_CSV = os.path.join(PASTA_TREINO, "chamadas_temp.csv")

INTERVALO_SCAN_PIDS = 2.0  # Atualiza a lista de PIDs do Chrome a cada 2s
_chrome_procs = {}
_ultimo_scan_pids = 0.0

os.makedirs(PASTA_TREINO, exist_ok=True)


def _atualizar_cache_chrome(agora):
    """Atualiza os handles dos processos chrome.exe periodicamente."""
    global _ultimo_scan_pids
    if (agora - _ultimo_scan_pids) < INTERVALO_SCAN_PIDS and _chrome_procs:
        return

    ativos = {}
    for proc in psutil.process_iter(['pid', 'name']):
        try:
            if proc.info['name'] and proc.info['name'].lower() == PROCESSO_ALVO:
                pid = proc.info['pid']
                ativos[pid] = _chrome_procs.get(pid, proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    _chrome_procs.clear()
    _chrome_procs.update(ativos)
    _ultimo_scan_pids = agora


def ler_contadores_chrome():
    """Lê contadores agregados apenas dos processos chrome.exe em cache + rede global."""
    agora = time.perf_counter()
    _atualizar_cache_chrome(agora)

    n_pids = 0
    io_ops = 0
    cpu_user = 0.0
    cpu_sys = 0.0
    mem_used = 0
    ctx_switches = 0
    mortos = []

    for pid, proc in list(_chrome_procs.items()):
        try:
            with proc.oneshot():
                io = proc.io_counters()
                cpu = proc.cpu_times()
                mem = proc.memory_info()
                ctx = proc.num_ctx_switches()

                n_pids += 1
                io_ops += (io.read_count + io.write_count)
                cpu_user += cpu.user
                cpu_sys += cpu.system
                mem_used += mem.rss
                ctx_switches += (ctx.voluntary + ctx.involuntary)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            mortos.append(pid)

    for pid in mortos:
        _chrome_procs.pop(pid, None)

    rede = psutil.net_io_counters()
    net_pkts = (rede.packets_sent + rede.packets_recv) if rede else 0

    return {
        'tempo': time.perf_counter(),
        'pids': n_pids,
        'io_ops': io_ops,
        'net_pkts': net_pkts,
        'cpu_user': cpu_user,
        'cpu_sys': cpu_sys,
        'mem_used': mem_used,
        'ctx_switches': ctx_switches,
    }


def capturar_procmon(duracao_s, stop_event):
    """Executa o ProcMon durante duracao_s (interrompível via stop_event) e exporta para CSV."""
    for f in (FICHEIRO_PML, FICHEIRO_CSV):
        if os.path.exists(f):
            os.remove(f)

    subprocess.Popen(
        [PROCMON_EXE, "/AcceptEula", "/Quiet", "/Minimized", "/BackingFile", FICHEIRO_PML],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    t_inicio = time.perf_counter()
    while (time.perf_counter() - t_inicio) < duracao_s and not stop_event.is_set():
        time.sleep(0.25)

    subprocess.run(
        [PROCMON_EXE, "/AcceptEula", "/Quiet", "/Terminate"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if stop_event.is_set():
        return False

    subprocess.run(
        [PROCMON_EXE, "/AcceptEula", "/Quiet", "/Minimized",
         "/OpenLog", FICHEIRO_PML, "/SaveAs", FICHEIRO_CSV],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return os.path.exists(FICHEIRO_CSV)