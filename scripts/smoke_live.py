"""Real local HTTP + speech-model + LLM smoke test, using only public sample audio."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import httpx
from community_butler.store import Store, uid
from community_butler.credentials import local_device_key
from community_butler.speech import ASR_DIR, read_wav


def main(executable=None):
    root=Path(__file__).resolve().parents[1]
    data=root/".runtime"/("live-"+uid()[:8]);data.mkdir(parents=True)
    models=Path.home()/"CommunityButlerData/models"
    (data/"server.json").write_text(json.dumps({"port":18765,"models_dir":str(models)}),encoding="utf-8")
    store = Store(data/"community.sqlite3")
    env=dict(os.environ,BUTLER_HOME=str(data),PYTHONIOENCODING="utf-8")
    logfile=(data/"server.log").open("wb")
    command=[str(executable),"server"] if executable else [sys.executable,"-m","community_butler","server"]
    process=subprocess.Popen(command,cwd=root,env=env,stdout=logfile,stderr=logfile,creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
    client=httpx.Client(base_url="http://127.0.0.1:18765",timeout=90,trust_env=False)
    report={"runtime":"packaged-exe" if executable else "source"}
    try:
        for _ in range(120):
            if process.poll() is not None:raise RuntimeError("Server exited: "+str(data/"server.log"))
            try:
                if client.get("/health").status_code==200:break
            except httpx.HTTPError:pass
            time.sleep(.25)
        else:raise RuntimeError("Server did not start")
        report["health"]=client.get("/health").json()
        admin={"Authorization":"Bearer "+local_device_key("community", store.path)}
        client.get("/auth/session",headers=admin).raise_for_status()
        result=client.post("/admin/members",headers=admin,json={"name":"公开测试录音","profile":"仅用于模型测试，非真实社区成员"});result.raise_for_status()
        member=result.json()
        raw=(models/ASR_DIR/"test_wavs/zh.wav").read_bytes()
        payload={"audio_b64":base64.b64encode(raw).decode()}
        started=time.monotonic()
        result=client.post(f"/admin/members/{member['id']}/voice",headers=admin,json=payload);result.raise_for_status()
        report["enrollment_seconds"]=round(time.monotonic()-started,2)
        devices=[]
        for location in ("测试地点 A","测试地点 B"):
            result=client.post("/admin/devices",headers=admin,json={"name":location,"location":location});result.raise_for_status()
            device=result.json();headers={"Authorization":"Bearer "+device["token"]}
            result=client.post("/v1/sessions",headers=headers,json={});result.raise_for_status()
            devices.append((device,headers,result.json()["session_id"]))
        def send(entry):
            device,headers,session=entry
            start=time.monotonic()
            result=client.post("/v1/turn",headers=headers,json={**payload,"event_id":uid(),"session_id":session,"captured_at":time.time()});result.raise_for_status()
            data=result.json()
            if data.get("response_id"):
                playback=client.post("/v1/playback",headers=headers,json={"session_id":session,"response_id":data["response_id"]});playback.raise_for_status()
                data["audio_bytes"]=len(base64.b64decode(playback.json()["audio_b64"]))
            return {"status":data["status"],"seconds":round(time.monotonic()-start,2),"audio_bytes":data.get("audio_bytes",0)}
        with ThreadPoolExecutor(max_workers=2) as pool:report["two_terminal_requests"]=list(pool.map(send,devices))
        memories=client.get("/admin/memories",headers=admin).json()
        report["transcripts"]=[m["text"] for m in memories]
        report["all_attributed"]=len(memories)==2 and all(m["member_id"]==member["id"] for m in memories)
        for _ in range(120):
            try:
                if httpx.get("http://127.0.0.1:8766/health",timeout=1,trust_env=False).status_code==200:break
            except httpx.HTTPError:pass
            time.sleep(.25)
        start=time.monotonic()
        llm=httpx.post("http://127.0.0.1:8766/v1/chat/completions",json={"model":"local","messages":[{"role":"system","content":"你是冷静温柔的社区管家，用中文不超过三句话回答。"},{"role":"user","content":"我今天有点累，怎么放松一下？"}],"temperature":0.3,"max_tokens":120},timeout=60,trust_env=False)
        llm.raise_for_status()
        report["llm_answer"]=llm.json()["choices"][0]["message"]["content"]
        report["llm_seconds"]=round(time.monotonic()-start,2)
        assert report["all_attributed"]
        assert any(item["audio_bytes"]>1000 for item in report["two_terminal_requests"])
        (root/(".runtime/packaged-report.json" if executable else ".runtime/live-report.json")).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    finally:
        client.close()
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
        logfile.close()
    time.sleep(.5)
    try:
        httpx.get("http://127.0.0.1:8766/health",timeout=1,trust_env=False)
        raise RuntimeError("Model child survived server termination")
    except (httpx.ConnectError, httpx.ConnectTimeout):
        print("Owned model process stopped with server.",flush=True)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--executable",type=Path)
    main(parser.parse_args().executable)
