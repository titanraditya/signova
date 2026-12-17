"""3D hand in the browser, driven by the Signova watch. No extra libraries, works offline.

    .venv/bin/python tools/watch_hand_web.py            # watch on USB
    .venv/bin/python tools/watch_hand_web.py --ble      # over Bluetooth
    .venv/bin/python tools/watch_hand_web.py --demo     # synthetic motion, no watch

The page opens by itself (http://127.0.0.1:8765). Drag = rotate the view, scroll = zoom.
Button "Kalibrasi": hold the hand flat (palm down, fingers straight forward) and still for 2 s.
Button "Selesai" (or Ctrl+C in the terminal) stops the tool.
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

import watch_hand3d as V  # noqa: E402  (frame sources + calibration/skeleton logic)
from signova import watch as W  # noqa: E402
from signova.rotations import FINGERS  # noqa: E402


class State:
    """Feeds frames into the viewer logic and keeps a JSON-ready snapshot for the page."""

    def __init__(self, side: str):
        self.viewer = V.Viewer(side)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.side = side

    def consume(self, q: queue.Queue) -> None:
        while not self.stop.is_set():
            try:
                t, f = q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self.lock:
                self.viewer.feed(t, f)

    def snapshot(self) -> dict:
        with self.lock:
            vw = self.viewer
            f, cal = vw.mon.last, vw.mon.cal
            pts = vw.points()
            out = {"msg": vw.msg, "side": self.side, "fps": round(vw.mon.fps, 1),
                   "sensors": W.mask_letters(f.ok_mask) if f is not None else "",
                   "calibrated": cal is not None, "calibrating": vw.mon.calibrating,
                   "pts": None if pts is None else np.round(pts, 4).tolist(),
                   "arm": np.round(vw.forearm(), 4).tolist(), "flex": None}
            if f is not None and cal is not None:
                out["flex"] = {n: (None if v != v else round(v)) for n, v in cal.flexion(f).items()}
            return out


PAGE = r"""<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8"><title>Signova - tangan 3D</title>
<style>
  html,body{margin:0;height:100%;background:#eef2f8;font-family:"Plus Jakarta Sans",system-ui,sans-serif;overflow:hidden}
  canvas{display:block;width:100vw;height:100vh;cursor:grab}
  #top{position:fixed;left:24px;top:18px;font-size:22px;font-weight:700;color:#1646d6;max-width:60vw}
  #sub{position:fixed;left:24px;top:54px;font-size:14px;color:#556}
  #panel{position:fixed;right:20px;top:18px;width:270px;background:#fff;border-radius:16px;padding:16px 18px;
         box-shadow:0 8px 24px rgba(22,70,214,.12)}
  #panel h3{margin:0 0 10px;font-size:15px;color:#123}
  .row{display:flex;align-items:center;margin:7px 0;font-size:14px}
  .row span{width:84px} .bar{flex:1;height:12px;background:#e6ebf5;border-radius:6px;overflow:hidden;margin:0 8px}
  .bar i{display:block;height:100%;width:0;border-radius:6px;background:linear-gradient(90deg,#2f7bff,#1646d6);transition:width .08s}
  .row b{width:44px;text-align:right;font-variant-numeric:tabular-nums}
  #btns{position:fixed;left:24px;bottom:22px;display:flex;gap:12px}
  button{font:600 16px inherit;border:0;border-radius:12px;padding:13px 20px;cursor:pointer;background:#dde5f2;color:#123}
  button.main{background:linear-gradient(135deg,#2f7bff,#1646d6);color:#fff}
  #help{position:fixed;right:24px;bottom:26px;font-size:13px;color:#667}
</style></head><body>
<canvas id="c"></canvas>
<div id="top">Menyambung...</div><div id="sub"></div>
<div id="panel"><h3>Tekukan jari</h3><div id="bars"></div></div>
<div id="btns">
  <button class="main" onclick="cmd('cal')">Kalibrasi (tangan datar)</button>
  <button onclick="setView(225,38)">Tampak belakang</button>
  <button onclick="setView(270,12)">Tampak samping</button>
  <button onclick="setView(20,18)">Tampak depan</button>
  <button onclick="cmd('quit')">Selesai</button>
</div>
<div id="help">seret = putar tampilan &nbsp;·&nbsp; scroll = zoom</div>
<script>
const NAMES={thumb:"Jempol",index:"Telunjuk",middle:"Tengah",ring:"Manis",pinky:"Kelingking"};
const bars=document.getElementById("bars");
for(const k in NAMES){bars.insertAdjacentHTML("beforeend",`<div class="row"><span>${NAMES[k]}</span><div class="bar"><i id="b_${k}"></i></div><b id="v_${k}">-</b></div>`)}
let S=null;
new EventSource("/stream").onmessage=e=>{S=JSON.parse(e.data)};
function cmd(c){fetch("/cmd",{method:"POST",body:JSON.stringify({c})}); if(c==="quit") document.getElementById("top").textContent="Selesai. Tab ini boleh ditutup."}

// ---------------------------------------------------------------- camera (W: X forward, Y left, Z up)
const cv=document.getElementById("c"), g=cv.getContext("2d");
let az=225, el=38, dist=0.42, target=[0.07,0,0];
function setView(a,e){az=a;el=e}
let drag=null;
cv.onmousedown=e=>{drag=[e.clientX,e.clientY];cv.style.cursor="grabbing"};
window.onmouseup=()=>{drag=null;cv.style.cursor="grab"};
window.onmousemove=e=>{if(!drag)return;az-=(e.clientX-drag[0])*0.4;el=Math.max(-80,Math.min(85,el+(e.clientY-drag[1])*0.3));drag=[e.clientX,e.clientY]};
cv.onwheel=e=>{dist=Math.max(0.25,Math.min(1.2,dist*(1+Math.sign(e.deltaY)*0.08)));e.preventDefault()};
function basis(){
  const a=az*Math.PI/180,e=el*Math.PI/180;
  const fwd=[-Math.cos(e)*Math.cos(a),-Math.cos(e)*Math.sin(a),-Math.sin(e)];      // camera looks along fwd
  const eye=[target[0]-fwd[0]*dist,target[1]-fwd[1]*dist,target[2]-fwd[2]*dist];
  let right=[fwd[1]*1-fwd[2]*0, fwd[2]*0-fwd[0]*1, 0]; const n=Math.hypot(...right)||1; right=right.map(v=>v/n);
  const up=[right[1]*fwd[2]-right[2]*fwd[1], right[2]*fwd[0]-right[0]*fwd[2], right[0]*fwd[1]-right[1]*fwd[0]];
  return {eye,fwd,right,up};
}
function proj(p,B,F,W,H){
  const d=[p[0]-B.eye[0],p[1]-B.eye[1],p[2]-B.eye[2]];
  const z=d[0]*B.fwd[0]+d[1]*B.fwd[1]+d[2]*B.fwd[2];
  const x=d[0]*B.right[0]+d[1]*B.right[1]+d[2]*B.right[2];
  const y=d[0]*B.up[0]+d[1]*B.up[1]+d[2]*B.up[2];
  return {x:W/2+x*F/z, y:H/2-y*F/z, z, s:F/z};
}

// ---------------------------------------------------------------- drawing helpers
const SKIN=[233,179,138], SKIN_D=[196,132,96], ARM=[205,210,220];
const rgb=(c,k=1,a=1)=>`rgba(${c.map(v=>Math.max(0,Math.min(255,v*k))|0).join(",")},${a})`;
const CHAINS={thumb:[1,2,3,4],index:[5,6,7,8],middle:[9,10,11,12],ring:[13,14,15,16],pinky:[17,18,19,20]};
const RADIUS={thumb:[.011,.0105,.0095],index:[.0095,.0088,.0078],middle:[.0098,.009,.008],ring:[.0094,.0086,.0076],pinky:[.0085,.0078,.007]};
function capsule(a,b,r,col){
  const lw=2*r*(a.s+b.s)/2;
  g.lineCap="round";
  g.strokeStyle=rgb(col,.78); g.lineWidth=lw+2; line(a,b);
  g.strokeStyle=rgb(col,1); g.lineWidth=lw; line(a,b);
  g.strokeStyle=rgb(col,1.16,.9); g.lineWidth=lw*.42; line({x:a.x-lw*.15,y:a.y-lw*.18},{x:b.x-lw*.15,y:b.y-lw*.18});
}
function line(a,b){g.beginPath();g.moveTo(a.x,a.y);g.lineTo(b.x,b.y);g.stroke()}
function ball(p,r,col){
  const R=r*p.s, gr=g.createRadialGradient(p.x-R*.35,p.y-R*.35,R*.1,p.x,p.y,R);
  gr.addColorStop(0,rgb(col,1.18)); gr.addColorStop(1,rgb(col,.8));
  g.fillStyle=gr; g.beginPath(); g.arc(p.x,p.y,R,0,7); g.fill();
}

function draw(){
  const Wd=cv.width=innerWidth*devicePixelRatio, Hd=cv.height=innerHeight*devicePixelRatio;
  g.setTransform(1,0,0,1,0,0); g.clearRect(0,0,Wd,Hd);
  const F=Math.min(Wd,Hd)*1.15, B=basis();
  if(S){
    document.getElementById("top").textContent=S.msg;
    document.getElementById("sub").textContent=`Jam ${S.side==="R"?"kanan":"kiri"}  ·  ${S.fps} data/detik  ·  sensor ${S.sensors}`;
    for(const k in NAMES){
      const v=S.flex?S.flex[k]:null;
      document.getElementById("v_"+k).textContent=v===null?"-":v+"°";
      document.getElementById("b_"+k).style.width=v===null?"0":Math.max(0,Math.min(100,v/1.2))+"%";
    }
  }
  if(!S||!S.pts){requestAnimationFrame(draw);return}
  const P=S.pts, arm=S.arm.map(v=>v*0.6);   // short forearm stub (7 cm): shows the wrist turn without hiding the hand
  // floor shadow (fixed floor under the hand)
  const floorZ=-0.16, sh=p=>proj([p[0],p[1],floorZ],B,F,Wd,Hd);
  g.save(); g.filter="blur(8px)"; g.globalAlpha=.09; g.strokeStyle="#000"; g.lineCap="round";
  const sw=(a,b,r)=>{const A=sh(a),Bp=sh(b); g.lineWidth=2*r*(A.s+Bp.s)/2; line(A,Bp)};
  sw([0,0,0],arm,0.019);
  for(const k in CHAINS){const c=[0,...CHAINS[k]]; for(let i=0;i<c.length-1;i++) sw(P[c[i]],P[c[i+1]],0.011)}
  g.restore();
  // primitives, painter's algorithm (far first)
  const prims=[], pp=P.map(p=>proj(p,B,F,Wd,Hd));
  const wrist=pp[0], armP=proj(arm,B,F,Wd,Hd);
  prims.push({z:(wrist.z+armP.z)/2+0.02, f:()=>capsule(armP,wrist,0.016,ARM)});
  // palm: filled polygon wrist - thumb base - index - middle - ring - pinky bases
  const palmIdx=[0,1,2,5,9,13,17];
  const n=(()=>{const a=P[5].map((v,i)=>v-P[0][i]), b=P[17].map((v,i)=>v-P[0][i]);   // palm normal (back of hand)
    const c=[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]; const m=Math.hypot(...c)||1; return c.map(v=>v/m)})();
  const light=[-0.3,0.4,0.85], lit=Math.abs(n[0]*light[0]+n[1]*light[1]+n[2]*light[2]);
  prims.push({z:palmIdx.reduce((s,i)=>s+pp[i].z,0)/palmIdx.length+0.004, f:()=>{
    g.fillStyle=rgb(SKIN,0.72+0.35*lit); g.strokeStyle=rgb(SKIN_D,.9); g.lineWidth=2; g.lineJoin="round";
    g.beginPath(); palmIdx.forEach((i,k)=>k?g.lineTo(pp[i].x,pp[i].y):g.moveTo(pp[i].x,pp[i].y)); g.closePath(); g.fill(); g.stroke();
    ball(wrist,0.02,SKIN_D)}});
  for(const k in CHAINS){
    const c=CHAINS[k];
    for(let i=0;i<3;i++){
      const a=pp[c[i]], b=pp[c[i+1]], r=RADIUS[k][i];
      prims.push({z:(a.z+b.z)/2, f:()=>{capsule(a,b,r,SKIN); ball(b,r*0.92,i===2?[240,190,160]:SKIN)}});
    }
    prims.push({z:pp[c[0]].z, f:()=>ball(pp[c[0]],RADIUS[k][0]*1.0,SKIN)});
  }
  prims.sort((p,q)=>q.z-p.z).forEach(p=>p.f());
  requestAnimationFrame(draw);
}
draw();
</script></body></html>
"""


def make_handler(state: State, server_holder: dict):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):   # quiet
            pass

        def do_GET(self):
            if self.path == "/":
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while not state.stop.is_set():
                        self.wfile.write(f"data: {json.dumps(state.snapshot())}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(1 / 30)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/cmd":
                self.send_error(404)
                return
            n = int(self.headers.get("Content-Length", 0))
            c = json.loads(self.rfile.read(n) or b"{}").get("c")
            if c == "cal":
                with state.lock:
                    state.viewer.recalibrate()
            elif c == "quit":
                state.stop.set()
                threading.Thread(target=server_holder["server"].shutdown, daemon=True).start()
            self.send_response(204)
            self.end_headers()

    return Handler


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--ble", action="store_true", help="lewat Bluetooth")
    src.add_argument("--demo", action="store_true", help="gerakan contoh tanpa jam")
    src.add_argument("--replay", help="putar ulang rekaman watch_serial.py --out")
    ap.add_argument("--port", help="port USB (bawaan: deteksi otomatis)")
    ap.add_argument("--side", choices=["R", "L"], default="R")
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="jangan buka browser otomatis")
    args = ap.parse_args(argv)

    state = State(args.side)
    q: queue.Queue = queue.Queue()
    if args.demo:
        target, targs = V.demo_source, (q, state.stop)
    elif args.replay:
        target, targs = V.replay_source, (q, state.stop, args.replay)
    elif args.ble:
        target, targs = V.ble_source, (q, state.stop, args.side)
    else:
        target, targs = V.usb_source, (q, state.stop, args.port)
    threading.Thread(target=target, args=targs, daemon=True).start()
    threading.Thread(target=state.consume, args=(q,), daemon=True).start()

    holder: dict = {}
    server = ThreadingHTTPServer(("127.0.0.1", args.http_port), make_handler(state, holder))
    server.daemon_threads = True
    holder["server"] = server
    url = f"http://127.0.0.1:{args.http_port}"
    print(f"Tangan 3D: {url}  (Ctrl+C untuk berhenti)")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.stop.set()
        server.server_close()
        time.sleep(0.3)   # let the source switch the watch's stream off
    return 0


if __name__ == "__main__":
    sys.exit(main())
