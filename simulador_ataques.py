import http.server
import json
import math
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
from datetime import datetime

PASTA_TREINO = os.path.join("collector", "treino")
FICHEIRO_POISSON = os.path.join(PASTA_TREINO, "modelo_poisson.json")
FICHEIRO_MARKOV = os.path.join(PASTA_TREINO, "modelo_markov.json")


FICHEIRO_ENSAIOS = os.path.join(PASTA_TREINO, "ensaios_ataque.log")


def registar_ensaio(texto):
    """Hora de início/fim de cada ensaio, para medir latência e falsos alarmes."""
    with open(FICHEIRO_ENSAIOS, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='milliseconds')} {texto}\n")


def terminar_arvore(proc):
    """Termina apenas a instância lançada pelo ensaio e os respetivos subprocessos."""
    if proc.poll() is None:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def encontrar_chrome():
    caminhos = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for c in caminhos:
        if os.path.exists(c):
            return c
    return None


def carregar_json(caminho):
    if not os.path.exists(caminho):
        print(f"[ERRO] Ficheiro não encontrado: {caminho}. Corre a Fase 1 no main.py primeiro.")
        return None
    with open(caminho, "r", encoding="utf-8") as f:
        return json.load(f)


def iniciar_servidor_local(html_conteudo):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.send_response(200)
                self.send_header("Content-type", "text/html")
                self.end_headers()
                self.wfile.write(html_conteudo.encode("utf-8"))
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass

        def log_message(self, format, *args):
            pass  # Silencioso

    class SilentTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, request, client_address):
            pass  # Ignora WinError 10054 quando o Chrome é terminado

    httpd = SilentTCPServer(("127.0.0.1", 0), Handler)
    porta = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, porta


# ==============================================================================
# OPÇÃO 1: ATAQUE POISSON (VOLUMÉTRICO / DoS)
# ==============================================================================
def ataque_poisson(chrome_exe):
    modelo = carregar_json(FICHEIRO_POISSON)
    if not modelo:
        return

    duracao = modelo["duracao_janela_s"]
    grupos = modelo["grupos"]

    print("\n=== [ATAQUE 1] SIMULAÇÃO VOLUMÉTRICA (POISSON / DoS) ===")
    print(f"Janela alvo: {duracao:.0f}s | Limiares a superar:")
    for g, d in grupos.items():
        print(f"  - {g:10s}: k_alerta = {d['k_alerta']} (mu={d['mu']:.2f})")
    print("Nota: não há garantia de que a carga ultrapasse todos os limiares.")

    # Página HTML/JS que gera carga local (memória, armazenamento e pedidos HTTP)
    html_stress = """
    <html><body><script>
      let lixo = [];
      setInterval(() => {
        // Aloca ~2 MB de RAM
        lixo.push(new Uint8Array(2 * 1024 * 1024).fill(42));
        if (lixo.length > 40) lixo = [];
        // Escreve no localStorage
        try { localStorage.setItem('stress_' + Math.random(), 'X'.repeat(50000)); } catch(e) { localStorage.clear(); }
        // Gera tráfego HTTP local
        fetch('/?t=' + Date.now()).catch(() => {});
      }, 150);
    </script></body></html>
    """

    httpd, porta = iniciar_servidor_local(html_stress)
    temp_dir = tempfile.mkdtemp(prefix="chrome_dos_")
    procs = []

    print(f"\n[ATAQUE EM CURSO] A injetar carga no chrome.exe durante {duracao:.0f}s (Ctrl+C para parar)...")
    registar_ensaio("INICIO ataque_poisson")
    t_inicio = time.perf_counter()

    try:
        # Lança instância principal de stress
        p_main = subprocess.Popen(
            [chrome_exe, "--headless=new", "--disable-gpu", f"--user-data-dir={temp_dir}",
             f"http://127.0.0.1:{porta}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        procs.append(p_main)

        # Alterna criação/fecho de sub-instâncias para forçar delta_pids > 0 (INIT)
        while (time.perf_counter() - t_inicio) < duracao:
            sub_dir = tempfile.mkdtemp(prefix="chrome_sub_")
            p_sub = subprocess.Popen(
                [chrome_exe, "--headless=new", "--disable-gpu", f"--user-data-dir={sub_dir}",
                 f"http://127.0.0.1:{porta}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            time.sleep(1.5)
            terminar_arvore(p_sub)
            shutil.rmtree(sub_dir, ignore_errors=True)

    except KeyboardInterrupt:
        print("\n[INFO] Ataque Poisson interrompido manualmente.")
    finally:
        for p in procs:
            terminar_arvore(p)
        registar_ensaio("FIM ataque_poisson")
        httpd.shutdown()
        time.sleep(1)
        shutil.rmtree(temp_dir, ignore_errors=True)
        print("[OK] Ataque Poisson terminado e recursos limpos.")


# ==============================================================================
# OPÇÃO 2: ATAQUE MARKOV (COMPORTAMENTAL / SEQUENCIAL)
# ==============================================================================
def ataque_markov(chrome_exe):
    modelo = carregar_json(FICHEIRO_MARKOV)
    if not modelo:
        return

    s_alerta = modelo["s_alerta"]
    w = modelo["tamanho_janela"]
    matriz = modelo["matriz"]

    # Identifica as 3 transições mais raras (maior surpresa) da matriz treinada
    transicoes = []
    for orig, dests in matriz.items():
        for dest, prob in dests.items():
            surpresa = -math.log(prob) if prob > 0 else float("inf")
            transicoes.append((surpresa, orig, dest, prob))
    transicoes.sort(reverse=True)

    print("\n=== [ATAQUE 2] SIMULAÇÃO COMPORTAMENTAL (MARKOV) ===")
    print(f"Alvo: {modelo['processo']} | Janela W={w} | Limiar S_alerta = {s_alerta:.4f}")
    print("Transições mais anómalas (maior surpresa) no modelo treinado:")
    for s_val, orig, dest, prob in transicoes[:3]:
        print(f"  - {orig:7s} -> {dest:7s} | P = {prob:.5f} | Surpresa = {s_val:.2f}")

    # Arranques curtos e repetidos, com a INTENÇÃO de desviar a sequência normal.
    # O script não controla as transições geradas: a lista acima é só informativa.
    httpd, porta = iniciar_servidor_local("<html><body>ok</body></html>")
    duracao_ataque = 25.0  # Cobre pelo menos 1 ciclo completo de 15s do ProcMon
    print(f"\n[ATAQUE EM CURSO] Arranques repetidos do Chrome durante {duracao_ataque:.0f}s...")
    registar_ensaio("INICIO ataque_markov")
    t_inicio = time.perf_counter()

    try:
        while (time.perf_counter() - t_inicio) < duracao_ataque:
            temp_dir = tempfile.mkdtemp(prefix="chrome_mkv_")
            # --dump-dom: arranque rápido, carrega a página local e termina
            proc = subprocess.Popen(
                [chrome_exe, "--headless=new", "--disable-gpu", "--no-first-run",
                 f"--user-data-dir={temp_dir}", "--dump-dom", f"http://127.0.0.1:{porta}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass   # o ensaio continua
            finally:
                terminar_arvore(proc)
                shutil.rmtree(temp_dir, ignore_errors=True)
    except KeyboardInterrupt:
        print("\n[INFO] Ataque Markov interrompido manualmente.")
    finally:
        httpd.shutdown()
        registar_ensaio("FIM ataque_markov")
        print("[OK] Ataque Markov terminado. Verifica os alertas no terminal do main.py.")


def main():
    chrome_exe = encontrar_chrome()
    if not chrome_exe:
        print("[ERRO] chrome.exe não encontrado nos caminhos padrão do Windows.")
        return

    while True:
        print("\n=== SIMULADOR DE ATAQUES (ALVO: chrome.exe) ===")
        print("1 - Ataque Poisson (Volumétrico / DoS)")
        print("2 - Ataque Markov  (Comportamental / Sequencial)")
        print("x - Sair")
        opcao = input("Opção: ").strip().lower()

        if opcao == "x":
            break
        elif opcao == "1":
            ataque_poisson(chrome_exe)
        elif opcao == "2":
            ataque_markov(chrome_exe)
        else:
            print("Opção inválida.")


if __name__ == "__main__":
    main()