import os
import re
import subprocess
import tempfile
import time
from collections import defaultdict
from urllib.parse import urlparse

import imageio_ffmpeg
import requests
import yt_dlp
from flask import Flask, Response, jsonify, request
from PIL import Image

app = Flask(__name__)
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

LINK = re.compile(
    r"^https?://([\w-]+\.)*(pinterest\.[a-z.]+|pin\.it|instagram\.com|instagr\.am)/\S+$",
    re.I,
)
CDNS = ("pinimg.com", "cdninstagram.com", "fbcdn.net")
UA = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"
}
MIMES = {"mp3": "audio/mpeg", "gif": "image/gif", "jpg": "image/jpeg",
         "png": "image/png", "webp": "image/webp"}
MAX_BYTES = 80 * 1024 * 1024
HITS = defaultdict(list)


def err(msg, code=400):
    return Response(msg, code, mimetype="text/plain")


def limited(n=15, window=3600):
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "")
    ip = ip.split(",")[0].strip()
    now = time.time()
    HITS[ip] = [t for t in HITS[ip] if now - t < window]
    if len(HITS[ip]) >= n:
        return True
    HITS[ip].append(now)
    return False


def host_ok(u):
    p = urlparse(u)
    return (p.hostname or "").endswith(CDNS) and p.scheme in ("http", "https")


def clean(name):
    return re.sub(r"[^\w.-]+", "_", name or "arquivo")[:60]


def via_ytdlp(link):
    opts = {"quiet": True, "skip_download": True,
            "format": "best[protocol^=http][ext=mp4]/best[protocol^=http]"}
    with yt_dlp.YoutubeDL(opts) as y:
        i = y.extract_info(link, download=False)
    if i.get("entries"):
        i = next(e for e in i["entries"] if e)
    if not host_ok(i["url"]):
        raise ValueError("url inesperada")
    return {"kind": "video", "title": i.get("title") or "video",
            "thumb": i.get("thumbnail"), "url": i["url"]}


def via_html(link):
    html = requests.get(link, headers=UA, timeout=15).text

    def og(p):
        m = re.search(r'<meta[^>]+property=["\']%s["\'][^>]+content=["\']([^"\']+)' % p, html)
        return m.group(1).replace("&amp;", "&") if m else None

    title = og("og:title") or "imagem"
    video, img = og("og:video"), og("og:image")
    if video and host_ok(video):
        return {"kind": "video", "title": title, "thumb": img, "url": video}
    if img and host_ok(img):
        big = re.sub(r"pinimg\.com/[^/]+/", "pinimg.com/originals/", img)
        try:
            ok = requests.head(big, headers=UA, timeout=8).status_code == 200
        except Exception:
            ok = False
        return {"kind": "image", "title": title, "thumb": img, "url": big if ok else img}
    raise ValueError("nada encontrado")


@app.post("/api/info")
def info():
    link = ((request.get_json(silent=True) or {}).get("url") or "").strip()
    if not LINK.match(link):
        return jsonify(error="Cole um link válido do Pinterest ou do Instagram."), 400
    for fn in (via_ytdlp, via_html):
        try:
            return jsonify(fn(link))
        except Exception:
            continue
    return jsonify(error="Não consegui pegar esse link. Tente outro."), 422


@app.get("/dl")
def dl():
    u = request.args.get("u", "")
    if not host_ok(u):
        return err("Link inválido.")
    r = requests.get(u, headers=UA, stream=True, timeout=20)
    ext = u.split("?")[0].rsplit(".", 1)[-1][:4]
    h = {"Content-Disposition": f'attachment; filename="{clean(request.args.get("name"))}.{ext}"',
         "Content-Type": r.headers.get("Content-Type", "application/octet-stream")}
    if r.headers.get("Content-Length"):
        h["Content-Length"] = r.headers["Content-Length"]
    return Response(r.iter_content(65536), headers=h)


@app.get("/convert")
def convert():
    u, fmt = request.args.get("u", ""), request.args.get("fmt", "")
    if not host_ok(u) or fmt not in MIMES:
        return err("Pedido inválido.")
    if limited():
        return err("Limite de conversões por hora atingido. Tente mais tarde.", 429)
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "src"), os.path.join(d, "out." + fmt)
        try:
            size = 0
            with requests.get(u, headers=UA, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(src, "wb") as f:
                    for c in r.iter_content(65536):
                        size += len(c)
                        if size > MAX_BYTES:
                            return err("Arquivo grande demais.", 413)
                        f.write(c)
            if fmt in ("jpg", "png", "webp"):
                im = Image.open(src)
                if fmt == "jpg":
                    im = im.convert("RGB")
                im.save(out, quality=92)
            elif fmt == "mp3":
                cmd = [FFMPEG, "-y", "-i", src, "-vn", "-b:a", "192k", out]
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            else:
                vf = ("fps=12,scale=480:-1:flags=lanczos,split[a][b];"
                      "[a]palettegen[p];[b][p]paletteuse")
                cmd = [FFMPEG, "-y", "-t", "15", "-i", src, "-vf", vf, "-loop", "0", out]
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            with open(out, "rb") as f:
                data = f.read()
        except Exception:
            return err("Não foi possível converter este arquivo.", 422)
    name = clean(request.args.get("name"))
    return Response(data, mimetype=MIMES[fmt],
                    headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'})


PAGE = """<!doctype html>
<html lang="pt-BR"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0d0b1a">
<title>Baixador de Vídeos e Imagens</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;min-height:100vh;font-family:system-ui,-apple-system,sans-serif;color:#f4f2ff;
background:radial-gradient(900px 500px at 10% -10%,#4b2bd1 0,transparent 60%),
radial-gradient(700px 500px at 100% 0,#e60a5a 0,transparent 55%),#0d0b1a;
display:flex;justify-content:center;padding:28px 16px 40px}
main{width:100%;max-width:460px}
.logo{font-size:13px;letter-spacing:.14em;text-transform:uppercase;color:#b9b2ff;font-weight:700}
h1{font-size:30px;line-height:1.1;margin:8px 0 6px}
h1 span{background:linear-gradient(90deg,#ff5f8f,#8f7bff);-webkit-background-clip:text;color:transparent}
.sub{color:#b4b0d0;margin:0 0 22px}
.card{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.12);
border-radius:20px;padding:16px;backdrop-filter:blur(12px)}
.row{display:flex;gap:8px}
input{flex:1;min-width:0;padding:15px;border-radius:14px;border:1px solid rgba(255,255,255,.15);
background:rgba(0,0,0,.35);color:#fff;font-size:16px;outline:none}
input:focus{border-color:#8f7bff}
button{border:0;border-radius:14px;font-size:16px;font-weight:700;color:#fff;cursor:pointer;
padding:15px 16px;background:linear-gradient(135deg,#ff3d7f,#7a5cff)}
button:disabled{opacity:.6}
button.ghost{background:rgba(255,255,255,.12);padding:15px 14px}
#go{width:100%;margin-top:10px}
.chips{display:flex;gap:8px;margin-top:12px;color:#b4b0d0;font-size:12px;flex-wrap:wrap}
.chips b{background:rgba(255,255,255,.1);padding:5px 10px;border-radius:99px;font-weight:600}
#res{margin-top:16px;display:none}
#res .media{width:100%;border-radius:14px;max-height:50vh;object-fit:contain;background:#000;display:block}
#ttl{margin:10px 2px 2px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#plat{color:#b4b0d0;font-size:13px;margin:0 2px 12px}
.opts{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.opts button{font-size:14px;padding:13px 8px}
.opts button:first-child{grid-column:1/-1}
#msg{margin-top:12px;min-height:20px;font-size:14px}
#msg.err{color:#ff9aa8}#msg.ok{color:#8dffc4}
footer{color:#7f7ba0;font-size:12px;margin-top:22px;text-align:center}
</style></head><body><main>
<div class="logo">Grátis · Rápido</div>
<h1>Baixe e converta <span>vídeos e imagens</span></h1>
<p class="sub">Cole um link do Pinterest ou do Instagram.</p>
<div class="card">
  <div class="row">
    <input id="u" placeholder="Cole o link aqui" inputmode="url" autocomplete="off">
    <button class="ghost" id="paste" aria-label="Colar">Colar</button>
  </div>
  <button id="go">Buscar</button>
  <div class="chips"><b>MP4</b><b>MP3</b><b>GIF</b><b>JPG</b><b>PNG</b><b>WebP</b></div>
  <div id="msg"></div>
  <div id="res">
    <div id="mediabox"></div>
    <div id="ttl"></div><div id="plat"></div>
    <div class="opts" id="opts"></div>
  </div>
</div>
<footer>Use apenas para referência pessoal. Respeite os direitos dos criadores.</footer>
</main>
<script>
const $=id=>document.getElementById(id);
function toast(t,bad){const m=$("msg");m.textContent=t;m.className=bad?"err":"ok"}
async function save(b,href){
  const old=b.textContent;b.disabled=true;b.textContent="Processando...";toast("");
  try{
    const r=await fetch(href);
    if(!r.ok)throw new Error(await r.text());
    const cd=r.headers.get("Content-Disposition")||"";
    const fn=(cd.match(/filename="([^"]+)"/)||[])[1]||"arquivo";
    const url=URL.createObjectURL(await r.blob());
    const a=document.createElement("a");a.href=url;a.download=fn;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),15000);toast("Pronto! Confira seus downloads.")
  }catch(e){toast((e.message||"Falhou").slice(0,140),1)}
  finally{b.disabled=false;b.textContent=old}
}
function show(d,link){
  const q="u="+encodeURIComponent(d.url)+"&name="+encodeURIComponent(d.title);
  const box=$("mediabox");box.innerHTML="";
  let el;
  if(d.kind==="video"){el=document.createElement("video");el.src=d.url;el.poster=d.thumb||"";
    el.controls=true;el.playsInline=true;el.preload="metadata"}
  else{el=document.createElement("img");el.src=d.thumb||d.url}
  el.className="media";box.appendChild(el);
  $("ttl").textContent=d.title;
  $("plat").textContent=/instagram|instagr[.]am/i.test(link)?"Instagram":"Pinterest";
  const opts=d.kind==="video"
   ?[["Vídeo MP4","/dl?"+q],["Áudio MP3","/convert?fmt=mp3&"+q],["GIF animado","/convert?fmt=gif&"+q]]
   :[["Original","/dl?"+q],["JPG","/convert?fmt=jpg&"+q],["PNG","/convert?fmt=png&"+q],["WebP","/convert?fmt=webp&"+q]];
  const o=$("opts");o.innerHTML="";
  opts.forEach(([t,h])=>{const b=document.createElement("button");b.textContent=t;
    b.onclick=()=>save(b,h);o.appendChild(b)});
  $("res").style.display="block";
}
$("paste").onclick=async()=>{
  try{$("u").value=await navigator.clipboard.readText();$("go").click()}
  catch(e){toast("Cole manualmente no campo.",1)}
};
$("go").onclick=async()=>{
  toast("");$("res").style.display="none";
  const link=$("u").value.trim();const b=$("go");
  b.disabled=true;b.textContent="Buscando...";
  try{
    const r=await fetch("/api/info",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({url:link})});
    const d=await r.json();
    if(!r.ok){toast(d.error,1);return}
    show(d,link);
  }catch(e){toast("Erro de conexão. Tente de novo.",1)}
  finally{b.disabled=false;b.textContent="Buscar"}
};
$("u").addEventListener("keydown",e=>{if(e.key==="Enter")$("go").click()});
</script></body></html>"""


@app.get("/")
def home():
    return Response(PAGE, mimetype="text/html")
