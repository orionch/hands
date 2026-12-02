# recipes.py - record and replay recipes. A successful recovery is only logged; the file is never rewritten.
from __future__ import annotations
import hashlib, json, os, tempfile, time
from pathlib import Path
_OPS=("click","type","key","wait")
_TYPES=set("BELMTCKOIW")
try:
    from fmtutil import clean as clean
except ImportError:  # standalone test: control chars, brackets, length
    def clean(s, maxlen=80):
        if s is None: return ""
        b=[]
        for ch in str(s):
            o=ord(ch)
            b.append(" " if ch in "\r\n\t" or o<32 or o==127 else ("⟦" if ch=="[" else "⟧" if ch=="]" else ch))
        t=" ".join("".join(b).split())
        return t if len(t)<=maxlen else t[:max(0,maxlen-1)]+"…"
def _store(s,n):
    if s is None: return ""
    return " ".join("".join(" " if ord(c)<32 or ord(c)==127 else c for c in str(s)).split())[:n]
def _root():
    return Path(os.environ.get("HANDS_RECIPES", os.path.join(os.path.dirname(os.path.abspath(__file__)), "recipes")))
def _local():
    env = os.environ.get("HANDS_BASE", "").strip()
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"),"AppData","Local"))/"hands"
def _slug(s):
    t=_store(s,64).strip(" .")
    if (not t) or t in (".","..") or any(c in t for c in '\\/:*?"<>|'): raise ValueError("bad name")
    return t
def _res(status, reason="", extra=""):
    head=("BLOCKED "+reason).strip() if status=="BLOCKED" else (f"{status} {reason}".strip() if reason and status!="OK" else status)
    return {"status":status,"reason":reason,"text":head if not extra else head+"\n"+extra}
def _aw(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8",newline="\n") as f:
            f.write(text); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise
def _rj(path):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except Exception: return None
def _log(obj):
    p=_local()/"recipe_log.jsonl"; p.parent.mkdir(parents=True, exist_ok=True)
    with open(p,"a",encoding="utf-8",newline="\n") as f:
        f.write(json.dumps(obj,ensure_ascii=False)+"\n"); f.flush(); os.fsync(f.fileno())
def _rpath(a,n): return _root()/a/f"{n}.json"
def _ppath(a,n): return _local()/"recipe_progress"/f"{a}_{n}.json"
def _fel(el):
    n=el.get("n",0); t=el.get("type") if el.get("type") in _TYPES else "?"; name=clean(el.get("name") or "",80)
    if el.get("password"): return f"[{n}]{t} {name} =•••"
    v=el.get("value") or ""
    return f"[{n}]{t} {name} ={clean(v,80)}" if v else f"[{n}]{t} {name}"
def _fels(els,lim=20):
    xs=list(els); lines=[_fel(e) for e in xs[:lim]]
    if len(xs)>lim: lines.append("...and "+str(len(xs)-lim))
    return "\n".join(lines)
def _exp(v):
    if isinstance(v,str): v=[v]
    if not isinstance(v,(list,tuple)): return []
    return [x for x in (_store(i,80) for i in list(v)[:8]) if x]
def _rel(el,win,given):
    if isinstance(given,(list,tuple)) and len(given)==2:
        try: return [round(float(given[0]),4),round(float(given[1]),4)]
        except (TypeError,ValueError): pass
    er=(el or {}).get("rect") if isinstance(el,dict) else None; wr=(win or {}).get("rect") if isinstance(win,dict) else None
    if not (er and wr and len(er)==4 and len(wr)==4 and wr[2] and wr[3]): return [0.5,0.5]
    return [round((er[0]+er[2]/2-wr[0])/float(wr[2]),4),round((er[1]+er[3]/2-wr[1])/float(wr[3]),4)]
def _danger(el,win):
    if not isinstance(el,dict): return False
    try:
        import policy
        d=policy.classify_target(el, win or {})
        return bool(isinstance(d,dict) and d.get("danger"))
    except Exception: return False
def _sel(el):
    el=el or {}; t=el.get("type") if el.get("type") in _TYPES else ""
    return {"type":t,"name":_store(el.get("name"),80),"aid":_store(el.get("aid"),120)}
def _eq(a,b): return _store(a,200)==_store(b,200)
def _match(els, sel):
    typ,aid,name=sel.get("type") or "",sel.get("aid") or "",sel.get("name") or ""
    pool=[e for e in els if _eq(e.get("type"),typ)] if typ else list(els)
    def one(hits):
        return hits[0] if len(hits)==1 else ("MULTI" if len(hits)>1 else None)
    if aid:
        hits=[e for e in pool if _eq(e.get("aid"),aid)]
        g=one(hits)
        if g=="MULTI" and name: g=one([e for e in hits if _eq(e.get("name"),name)])
        if isinstance(g,dict) or g=="MULTI": return g
    if not name: return None
    return one([e for e in pool if _eq(e.get("name"),name)])
def _cands(els, sel):
    typ=(sel.get("type") or ""); name=(sel.get("name") or "").lower()
    pool=[e for e in els if not typ or _eq(e.get("type"),typ)] or list(els)
    def sc(e):
        n=(e.get("name") or "").lower()
        return 3 if name and n==name else 2 if name and n and (name in n or n in name) else (1 if name and set(name.split())&set(n.split()) else 0)
    return sorted(pool, key=sc, reverse=True)[:6]
def _met(snap, expect):
    if not expect: return True
    blob="\n".join(_store(e.get("name"),120).lower()+"\n"+("" if e.get("password") or not e.get("value") else _store(e.get("value"),120).lower()) for e in (snap.get("elements") or []))
    return all(_store(x,80).lower() in blob for x in expect)
def _load(app, name):
    data=_rj(_rpath(app,name)); steps=(data or {}).get("steps") if isinstance(data,dict) else None
    if not isinstance(data,dict) or data.get("version")!=1 or not isinstance(steps,list) or len(steps)>100: return None
    out=[]
    for s in steps:
        if not isinstance(s,dict) or s.get("op") not in _OPS: return None
        sel=s.get("sel") if isinstance(s.get("sel"),dict) else {}; sec=bool(s.get("secret")); rel=s.get("rel")
        if not (isinstance(rel,list) and len(rel)==2): rel=[0.5,0.5]
        try: rel=[float(rel[0]),float(rel[1])]
        except (TypeError,ValueError): rel=[0.5,0.5]
        out.append({"op":s["op"],"rel":rel,"secret":sec,"danger":bool(s.get("danger")),"expect":_exp(s.get("expect")),
            "keys":_store(s.get("keys"),200),"until":_store(s.get("until"),200),
            "text":None if sec or s.get("text") is None else _store(s.get("text"),500),
            "sel":{"type":_store(sel.get("type"),4),"name":_store(sel.get("name"),80),"aid":_store(sel.get("aid"),120)}})
    return {"app":app,"name":name,"version":1,"steps":out}
def list_recipes():
    root=_root(); out=[]
    if not root.is_dir(): return out
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(d.glob("*.json")):
            m=_rj(f)
            if isinstance(m,dict) and m.get("version")==1:
                out.append({"app":m.get("app") or d.name,"name":m.get("name") or f.stem,"path":str(f),"steps":len(m.get("steps") or [])})
    return out
class Recorder:
    def __init__(self):
        self._rec=None; self._path=None
    def start(self, app, name):
        app,name=_slug(app),_slug(name)
        self._rec={"app":app,"name":name,"version":1,"steps":[]}; self._path=_rpath(app,name)
        return str(self._path)
    def add(self, op, el, win, **kw):
        if self._rec is None: raise RuntimeError("not started")
        if op not in _OPS: raise ValueError("bad op")
        if len(self._rec["steps"])>=100: raise RuntimeError("too many steps")
        sec=bool(kw.get("secret",False))
        step={"op":op,"sel":_sel(el),"rel":_rel(el,win,kw.get("rel")),"secret":sec,
            "text":None if sec or kw.get("text") is None else _store(kw.get("text"),500),
            "keys":_store(kw.get("keys"),200),"until":_store(kw.get("until"),200),
            "danger":bool(kw.get("danger",False)) or _danger(el,win),"expect":_exp(kw.get("expect"))}
        self._rec["steps"].append(step); return step
    def stop(self):
        if self._rec is None: raise RuntimeError("not started")
        path=self._path; _aw(path, json.dumps(self._rec, ensure_ascii=False, indent=2))
        self._rec=None; self._path=None; return str(path)
class Runner:
    def __init__(self, ops, judge):
        self.ops=ops or {}; self.judge=judge
    def run(self, app, name, window_spec, confirm=False, resume=False):
        try: app,name=_slug(app),_slug(name)
        except ValueError: return _res("ERROR","name")
        if isinstance(window_spec,str) and len(window_spec)>2000: return _res("ERROR","spec")
        recipe=_load(app,name)
        if not recipe: return _res("ERROR","not_found")
        steps,pp,start=recipe["steps"],_ppath(app,name),0
        if pp.is_file():
            prog=_rj(pp); i=prog.get("step") if isinstance(prog,dict) else None
            if not isinstance(i,int): return _res("BLOCKED","resume_needed step=?")
            if not resume: return _res("BLOCKED", f"resume_needed step={i}")
            start=i+1  # a broken step is not repeated; continue from the next one
        if start>=len(steps):
            self._clr(pp); return _res("OK")
        for i in range(start,len(steps)):
            if (__import__("pathlib").Path(__import__("tempfile").gettempdir())/"hands"/"STOP").exists(): return _res("STOPPED")
            step=steps[i]
            win,snap,err=self._grab(window_spec)
            if err: return err
            el,err=self._resolve(step,snap,win,app,name,i)
            if err: return err
            if step.get("danger") and not confirm:
                return _res("NEED_CONFIRM", f"danger step={i}", _fel(el) if isinstance(el,dict) else step["op"])
            if step["op"]=="type" and step.get("secret"): return _res("ERROR","secret")
            _aw(pp, json.dumps({"step":i,"state":"attempt"}, ensure_ascii=False))
            bad=self._act(step,win,el if isinstance(el,dict) else None)
            if bad: return bad
            snap2=self._take(win)
            if snap2 is None: return _res("ERROR","snapshot")
            outcome="ok" if _met(snap2, step.get("expect") or []) else self._jres(step,snap2)
            if outcome in ("fail","unknown"):
                kind="ERROR" if outcome=="fail" else "AMBIGUOUS"
                return _res(kind, f"{outcome} step={i}", _fels(snap2.get("elements") or []))
            _aw(pp, json.dumps({"step":i,"state":"done"}, ensure_ascii=False))
        self._clr(pp); return _res("OK")
    def _grab(self, spec):
        try: win=self.ops["find_window"](spec)
        except Exception: return None,None,_res("ERROR","window")
        snap=self._take(win) if win else None
        return (win,snap,None) if win and snap else (None,None,_res("ERROR","window" if not win else "snapshot"))
    def _take(self, win):
        try:
            s=self.ops["take"](win); return s if isinstance(s,dict) else None
        except Exception: return None
    def _resolve(self, step, snap, win, app, name, i):
        sel=step.get("sel") or {}
        need=step["op"] in ("click","type") or any(sel.get(k) for k in ("type","name","aid"))
        if not need: return None,None
        got=_match(snap.get("elements") or [], sel)
        if isinstance(got,dict): return got,None
        el,why=self._pick(snap,step,win,app,name,i)
        if why=="confirm":
            return None,_res("NEED_CONFIRM", f"model step={i}", _fel(el) if isinstance(el,dict) else "")
        if not isinstance(el,dict):
            return None,_res("AMBIGUOUS", f"no_target step={i}", _fels(_cands(snap.get("elements") or [], sel)))
        return el,None
    def _pick(self, snap, step, win, app, name, i):
        cands=_cands(snap.get("elements") or [], step.get("sel") or {})
        fn=getattr(self.judge,"pick",None) if self.judge else None
        if not cands or not fn: return None,"none"
        try: ans=fn(cands, f"{step['op']} {clean((step.get('sel') or {}).get('name') or '',40)}") or {}
        except Exception: return None,"none"
        if not isinstance(ans,dict) or ans.get("accepted") is False: return None,"none"
        if ans.get("status")=="NEED_CONFIRM" or ans.get("danger"): return cands[0],"confirm"
        el=None
        if ans.get("n") is not None: el=next((e for e in cands if e.get("n")==ans.get("n")), None)
        elif ans.get("choice") is not None:
            try: idx=int(ans["choice"])-1
            except (TypeError,ValueError): idx=-1
            if 0<=idx<len(cands): el=cands[idx]
        if not isinstance(el,dict): return None,"none"
        if _danger(el, win): return el,"confirm"
        raw=el.get("name") or ""
        _log({"ts":time.time(),"kind":"recover","app":app,"recipe":name,"step":i,"n":el.get("n"),"label_hash":hashlib.sha1(_store(raw,200).encode()).hexdigest()[:12],"name_len":len(raw)})
        return el,"ok"
    def _jres(self, step, snap):
        fn=getattr(self.judge,"result",None) if self.judge else None
        if not fn: return "fail"
        try: out=fn(step, snap, step.get("expect") or []) or {}
        except Exception: return "unknown"
        oc=out.get("outcome") if isinstance(out,dict) else None
        return oc if oc in ("ok","fail","unknown") else "unknown"
    def _act(self, step, win, el):
        op=step["op"]
        try:
            if op=="click": r=self.ops["click"](win, el, step.get("rel") or [0.5,0.5])
            elif op=="type": r=self.ops["set_text"](win, el, step.get("text") or "")
            elif op=="key": r=self.ops["key"](win, el, step.get("keys") or "")
            else: r=self.ops["wait"](win, step.get("until") or "")
        except Exception: return _res("ERROR","op")
        if isinstance(r,dict) and r.get("status") not in (None,"OK","CHANGED","NOCHANGE"):
            return _res(r.get("status") or "ERROR", str(r.get("reason") or "op"), r.get("text") or "")
        return None
    @staticmethod
    def _clr(p):
        try:
            if p.is_file(): p.unlink()
        except OSError: pass
def selftest():
    import shutil
    td=tempfile.mkdtemp(prefix="hands_rec_")
    old={k:os.environ.get(k) for k in ("HANDS_RECIPES","LOCALAPPDATA")}
    os.environ["HANDS_RECIPES"]=os.path.join(td,"recipes"); os.environ["LOCALAPPDATA"]=os.path.join(td,"local")
    try: _tests()
    finally:
        for k,v in old.items():
            os.environ.pop(k,None) if v is None else os.environ.__setitem__(k,v)
        shutil.rmtree(td, ignore_errors=True)
def _tests():
    W={"hwnd":1,"rect":[0,0,800,600],"exe":"notepad.exe","title":"t"}
    B={"n":1,"type":"B","name":"Save","aid":"btnSave","rect":[10,10,80,24]}
    E={"n":2,"type":"E","name":"Name","aid":"ed","rect":[10,40,100,20]}
    P={"n":3,"type":"E","name":"Pw","aid":"pw","rect":[10,70,80,20],"password":True}
    D={"n":4,"type":"B","name":"Delete","aid":"btnDelete","rect":[10,100,80,24]}
    R={"n":9,"type":"T","name":"Ready","aid":"","rect":[0,0,10,10]}
    class J:
        def __init__(self): self.m=0
        def pick(self,cs,goal=""): self.m+=1; return {"n":cs[0]["n"],"accepted":True}
        def result(self,s,sn,ex): self.m+=1; return {"outcome":"ok"}
    def ops(box):
        st={"c":[],"t":[]}; ok={"status":"OK","reason":"","text":"OK"}
        def click(w,el,rel): st["c"].append(el["n"]); return ok
        def set_text(w,el,text): st["t"].append(text); return ok
        return {"find_window":lambda spec:W,"take":lambda w:{"hwnd":1,"elements":box["e"],"truncated":False},
                "click":click,"set_text":set_text,"key":lambda w,el,k:ok,"wait":lambda w,u:ok},st
    rec=Recorder(); rec.start("demo","sec"); rec.add("type",P,W,text="s3cret",secret=True); rec.add("click",D,W,danger=True)
    raw=Path(rec.stop()).read_text(encoding="utf-8"); js=json.loads(raw)
    assert "s3cret" not in raw and js["steps"][0]["text"] is None and js["steps"][1]["danger"] is True
    rec=Recorder(); rec.start("demo","ok"); rec.add("click",B,W,expect=["Ready"]); rec.add("type",E,W,text="hello",expect=["Ready"]); rec.stop()
    box={"e":[B,E,R]}; o,st=ops(box); j=J(); r=Runner(o,j).run("demo","ok","notepad")
    assert r["status"]=="OK" and r["text"].splitlines()[0]=="OK" and j.m==0 and st["c"]==[1] and st["t"]==["hello"] and not _ppath("demo","ok").exists()
    rec=Recorder(); rec.start("demo","ren"); rec.add("click",{"n":1,"type":"B","name":"Save","aid":"","rect":[10,10,80,24]},W,expect=["Ready"])
    pr=Path(rec.stop()); before=pr.read_text(encoding="utf-8"); box["e"]=[{"n":7,"type":"B","name":"SaveNow","aid":"","rect":[10,10,80,24]},R]
    o,st=ops(box); j=J(); r=Runner(o,j).run("demo","ren","notepad")
    assert r["status"]=="OK" and j.m==1 and st["c"]==[7] and pr.read_text(encoding="utf-8")==before
    assert "SaveNow" not in (_local()/"recipe_log.jsonl").read_text(encoding="utf-8")
    rec=Recorder(); rec.start("demo","dang"); rec.add("click",D,W,danger=True); rec.stop()
    box["e"]=[D,R]; o,st=ops(box); r=Runner(o,J()).run("demo","dang","notepad")
    assert r["status"]=="NEED_CONFIRM" and st["c"]==[]
    rec=Recorder(); rec.start("demo","pow"); rec.add("click",B,W,expect=["Ready"]); rec.add("click",D,W,expect=["Ready"]); rec.stop()
    box["e"]=[B,D,R]; _aw(_ppath("demo","pow"), json.dumps({"step":0,"state":"attempt"}))
    o,st=ops(box); r=Runner(o,J()).run("demo","pow","notepad")
    assert r["status"]=="BLOCKED" and "resume_needed step=0" in r["text"] and st["c"]==[]
    o,st=ops(box); r=Runner(o,J()).run("demo","pow","notepad", confirm=True, resume=True)
    assert r["status"]=="OK" and st["c"]==[4] and not _ppath("demo","pow").exists() and any(x["name"]=="ok" for x in list_recipes())
if __name__=="__main__":
    selftest(); print("selftest OK")
