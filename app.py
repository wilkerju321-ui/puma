#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json, os, re, secrets, socket, threading, time, urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
ARQ = os.path.join(BASE, "estado.json")

SENHA = "puma2026"     # <<< TROQUE
PORTA = int(os.environ.get("PORT", "8000"))
INTERVALO = 15         # segundos entre consultas ao PagueZy

_lock = threading.Lock()
_sessoes = set()
EST = {"fonte": "", "link": "", "codigo": "", "qrcode": "", "valor": 0,
       "validade": 5, "expira_em": 0, "status": "vazio", "mostrar_valor": True}


def carregar():
    try:
        with open(ARQ, encoding="utf-8") as f:
            d = json.load(f)
        for k in EST:
            if k in d:
                EST[k] = d[k]
    except Exception:
        pass


def salvar():
    with open(ARQ, "w", encoding="utf-8") as f:
        json.dump(EST, f, ensure_ascii=False, indent=2)


def ler(nome):
    with open(os.path.join(BASE, nome), encoding="utf-8") as f:
        return f.read()


def extrair_id(url):
    url = (url or "").strip()
    m = re.search(r"/p/([0-9a-fA-F-]{8,})", url) or \
        re.search(r"transaction_id=([0-9a-fA-F-]{8,})", url)
    if m:
        return m.group(1)
    if re.fullmatch(r"[0-9a-fA-F-]{8,}", url):
        return url
    return None


def consultar(txid):
    req = urllib.request.Request(
        "https://paguezy.com/api/checkout/payment/" + txid,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def aplicar(d):
    if d.get("status") == "paid":
        EST["status"] = "pago"
    elif d.get("qr_expired") or d.get("status") in ("expired", "failed"):
        EST["status"] = "expirado"
    else:
        EST["status"] = "pendente"

    if d.get("pix_qrcode"):
        EST["qrcode"] = d["pix_qrcode"]
    if d.get("pix_copy_paste"):
        EST["codigo"] = d["pix_copy_paste"]
    if d.get("amount"):
        EST["valor"] = int(d["amount"])

    exp = d.get("expires_at")
    if exp:
        try:
            t = int(time.mktime(datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").timetuple()))
            resta = t - time.time()
            EST["expira_em"] = t if -60 < resta < 7200 else int(time.time()) + EST["validade"] * 60
        except Exception:
            pass


def vigia():
    while True:
        time.sleep(INTERVALO)
        with _lock:
            txid = extrair_id(EST["fonte"])
            st = EST["status"]
        if not txid or st in ("pago", "expirado"):
            continue
        try:
            d = consultar(txid)
            with _lock:
                aplicar(d)
                salvar()
        except Exception:
            pass


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _base(self, code, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, obj, code=200):
        self._base(code, "application/json; charset=utf-8")
        self.wfile.write(json.dumps(obj).encode("utf-8"))

    def _html(self, texto):
        self._base(200, "text/html; charset=utf-8")
        self.wfile.write(texto.encode("utf-8"))

    def _logado(self):
        for p in self.headers.get("Cookie", "").split(";"):
            k, _, v = p.strip().partition("=")
            if k == "sessao" and v in _sessoes:
                return True
        return False

    def _corpo(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        rota = urlparse(self.path).path
        if rota == "/":
            return self._html(ler("cliente.html"))
        if rota == "/admin":
            return self._html(ler("admin.html"))
        if rota == "/api/estado":
            with _lock:
                dados = dict(EST)
            dados["agora"] = int(time.time())
            dados["logado"] = self._logado()
            return self._json(dados)
        if rota == "/favicon.ico":
            self._base(204, "image/x-icon")
            return
        self._base(404, "text/plain; charset=utf-8")
        self.wfile.write(b"404")

    def do_POST(self):
        rota = urlparse(self.path).path
        d = self._corpo()

        if rota == "/api/login":
            if d.get("senha") == SENHA:
                t = secrets.token_hex(16)
                _sessoes.add(t)
                self._base(200, "application/json; charset=utf-8",
                           {"Set-Cookie": f"sessao={t}; Path=/; HttpOnly; SameSite=Lax"})
                return self.wfile.write(b'{"ok":true}')
            return self._json({"ok": False, "erro": "Senha incorreta"}, 401)

        if rota == "/api/logout":
            for p in self.headers.get("Cookie", "").split(";"):
                k, _, v = p.strip().partition("=")
                if k == "sessao":
                    _sessoes.discard(v)
            self._base(200, "application/json; charset=utf-8",
                       {"Set-Cookie": "sessao=; Path=/; Max-Age=0"})
            return self.wfile.write(b'{"ok":true}')

        if not self._logado():
            return self._json({"ok": False, "erro": "nao autorizado"}, 401)

        if rota == "/api/estado":
            fonte = str(d.get("fonte", EST["fonte"])).strip()
            txid = extrair_id(fonte) if fonte else None

            if fonte and not txid:
                return self._json({"ok": False, "erro": "Link do PagueZy inválido"}, 400)

            if txid:
                try:
                    dados = consultar(txid)
                except Exception as e:
                    return self._json({"ok": False, "erro": "Não consegui abrir o link: " + str(e)}, 502)
                if not dados.get("pix_copy_paste") and not dados.get("pix_qrcode"):
                    return self._json({"ok": False, "erro": "Esse link não tem Pix ativo"}, 400)
                with _lock:
                    EST["fonte"] = fonte
                    EST["link"] = ""
                    EST["qrcode"] = ""
                    EST["codigo"] = ""
                    EST["valor"] = 0
                    aplicar(dados)
                    salvar()
                return self._json({"ok": True, "status": EST["status"]})

            with _lock:
                if "link" in d:
                    EST["link"] = str(d["link"]).strip()
                if "codigo" in d:
                    EST["codigo"] = str(d["codigo"]).strip()
                if "validade" in d:
                    try:
                        EST["validade"] = max(1, min(60, int(d["validade"])))
                    except Exception:
                        EST["validade"] = 5
                EST["fonte"] = ""
                EST["qrcode"] = ""
                EST["status"] = "pendente" if (EST["link"] or EST["codigo"]) else "vazio"
                EST["expira_em"] = int(time.time()) + EST["validade"] * 60
                salvar()
            return self._json({"ok": True})

        if rota == "/api/buscar":
            with _lock:
                txid = extrair_id(EST["fonte"])
            if not txid:
                return self._json({"ok": False, "erro": "Nenhum link salvo"}, 400)
            try:
                dados = consultar(txid)
            except Exception as e:
                return self._json({"ok": False, "erro": str(e)}, 502)
            with _lock:
                aplicar(dados)
                salvar()
            return self._json({"ok": True, "status": EST["status"]})

        if rota == "/api/expirar":
            with _lock:
                EST["expira_em"] = 0
                EST["status"] = "expirado"
                salvar()
            return self._json({"ok": True})

        if rota == "/api/mostrar_valor":
            with _lock:
                EST["mostrar_valor"] = bool(d.get("mostrar_valor"))
                salvar()
            return self._json({"ok": True})

        self._json({"ok": False, "erro": "rota"}, 404)


def ips():
    out = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        out.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return out


if __name__ == "__main__":
    carregar()
    threading.Thread(target=vigia, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORTA), H)
    print("=" * 52)
    print("  SERVIDOR NO AR")
    print(f"  Cliente : http://localhost:{PORTA}/")
    for ip in ips():
        print(f"  Rede    : http://{ip}:{PORTA}/")
    print(f"  Painel  : http://localhost:{PORTA}/admin")
    print(f"  Senha   : {SENHA}")
    print("=" * 52)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
