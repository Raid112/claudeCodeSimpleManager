"""Render da aba SDK (web/js/sdk-view.js) num Edge headless de verdade, sem o app.

Cobre: snapshot, texto em streaming (delta -> bolha final), grupo de tools, diff escapado,
card de pergunta (AskUserQuestion) e a resposta enviada, contador de cache.

python tests/sdk_view_check.py   (pula se o Edge não estiver instalado)
"""
import html
import json
import os
import re
import subprocess
import sys
import tempfile

EDGE = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
edge = next((p for p in EDGE if os.path.exists(p)), None)
if not edge:
    print("Edge não encontrado: pulando")
    sys.exit(0)

page = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sdk-view-render.html")
out = subprocess.run([edge, "--headless=new", "--disable-gpu", "--allow-file-access-from-files",
                      "--user-data-dir=" + tempfile.mkdtemp(), "--dump-dom", "file:///" + page.replace("\\", "/")],
                     capture_output=True, text=True, encoding="utf-8", timeout=90).stdout
m = re.search(r"(RESULT|JSERR)([^<]*)", out)
PASS, FAIL = 0, 0


def check(cond, label):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if cond else (PASS, FAIL + 1)
    print("  ok  " if cond else "  FAIL", label)


check(m is not None and m.group(1) == "RESULT", "página rodou sem erro de JS: " + (m.group(0)[:200] if m else "sem saída"))
r = json.loads(html.unescape(m.group(2))) if m and m.group(1) == "RESULT" else {}
check(r.get("liveBefore") == 1 and r.get("liveAfter") == 0, "deltas viram uma bolha ao vivo que some com o texto final")
check(r.get("texts") == ["velho ok", "parcial final"], "texto final substitui o parcial, sem duplicar")
check(r.get("groups") == 1 and r.get("groupOpen") is False, "3 tools seguidas viram um grupo, fechado depois")
check("Bash ×2" in (r.get("sumAfter") or ""), "resumo do grupo conta por tool")
check(r.get("groups") == 1, "card de permissão no meio não quebra o grupo")
check("(1 rodando)" in (r.get("sumAfter") or "") and "erro" not in (r.get("sumAfter") or ""), "resultado depois da permissão ainda atualiza o grupo")
check(r.get("diffAdd") == "+ x = 2\n+ &lt;b&gt;", "diff renderiza linhas + e escapa HTML")
check(r.get("barAsk") == "● pergunta pra você" and r.get("barAfter") == "SDK", "barra mostra a pergunta e volta depois")
check(r.get("sent", [])[:1] == [{"type": "sdk.answer", "rid": "r1", "answers": {"Cor?": "Verde"}}], "Responder manda sdk.answer com a opção")
check(r.get("modelVal") == "claude-opus-5-5" and r.get("modeVal") == "plan", "evento config ajusta os seletores (modelo fora da lista entra)")
check(r.get("cfgSent") == [{"type": "sdk.config", "effort": "low"}], "trocar o effort manda sdk.config")
check(r.get("ctx") == "ctx 72%" and "low" in (r.get("ctxCls") or ""), "contexto em %, amarelo a partir de 70")
check(r.get("qDone") == "sdk-q done", "card da pergunta fica respondido")
check(r.get("userImg") == "📎 2 imagens", "bolha do usuário mostra as imagens")
check(r.get("cache") == "cache 60min" and r.get("lastUserMessageTimeOk"), "cache contado do ts do evento")
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
