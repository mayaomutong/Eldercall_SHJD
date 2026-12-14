from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .config import chat_endpoint, home, settings


def serve():
    import uvicorn
    from .store import Store
    from .runtime import ModelProcess, discover_llm
    from .server import create_app
    config=settings()
    store=Store()
    if config["host"] not in ("127.0.0.1","localhost","::1") and not (config.get("tls_cert") and config.get("tls_key")):
        raise RuntimeError("远程监听需要设置 tls_cert 与 tls_key；默认仅允许本机访问。")
    model_process=None
    sync_worker=None
    try:
        if config.get("llm_url"):
            config["llm_api_key"] = os.environ.get("BUTLER_LLM_API_KEY") or config["llm_api_key"]
            chat_endpoint(config["llm_url"], config["llm_api_key"])
        elif local := discover_llm(config):
            import socket
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1",8766))==0:
                    raise RuntimeError("8766 端口已被占用；请停止旧的模型后台后重试。")
            model_process=ModelProcess(*local, home()/"model.log")
            config["llm_url"]="http://127.0.0.1:8766/v1"
            config["llm_model"]="local"
            config["llm_api_key"]=""
        app=create_app(store=store,config=config)
        if config.get("life_graph_sync") is True and not getattr(sys, "frozen", False):
            from .life_worker import LifeWorker
            sync_worker = LifeWorker(home())
            sync_worker.start()
        uvicorn.run(app,host=config["host"],port=int(config["port"]),
                    ssl_certfile=config.get("tls_cert") or None,ssl_keyfile=config.get("tls_key") or None,
                    access_log=False,log_level="info",limit_concurrency=24,timeout_keep_alive=5)
    finally:
        if sync_worker:sync_worker.close()
        if model_process:model_process.close()


def main():
    parser=argparse.ArgumentParser(description="挪德卡莱社区管家 · 原生桌面与共享后台")
    parser.add_argument("command",nargs="?",default="desktop",choices=["desktop","operations","care","server","terminal","preview","backup","doctor","demo"])
    parser.add_argument("--device",help="终端配置文件")
    parser.add_argument("--output",help="备份输出路径")
    parser.add_argument("--version",action="version",version=__version__)
    args=parser.parse_args()
    if sys.stdout is None:
        log_target = home() / ("terminal.log" if args.command == "terminal" else "application.log")
        sys.stdout = open(log_target, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:sys.stderr=sys.stdout
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "terminal":
        logging.getLogger("httpx").setLevel(logging.WARNING)
    from .shared_workspace import activate
    activate(args.command, args.device)
    if args.command=="server":serve()
    elif args.command=="demo":
        from .demo import run_demo
        return run_demo()
    elif args.command=="backup":
        from .store import Store
        if not args.output:parser.error("backup requires --output")
        Store().backup(Path(args.output))
        print("Backup completed.")
    elif args.command=="doctor":
        import json
        from .native import prepare_qt
        icu_library=prepare_qt()
        from PySide6.QtCore import qVersion
        from PySide6.QtWidgets import QApplication
        from .gui import Workbench, load_fonts, STYLE
        app=QApplication.instance() or QApplication([])
        load_fonts()
        app.setStyleSheet(STYLE)
        window=Workbench()
        window.winId()  # Exercise the native Windows platform plugin without showing a window.
        app.processEvents()
        if args.output:
            if not window.grab().save(args.output):
                raise RuntimeError("Cannot save diagnostic screenshot")
        print(json.dumps({"qt_version":qVersion(),"qt_platform":app.platformName(),"icu_library":icu_library,"native_window_created":True},ensure_ascii=False))
        window.close()
        from .speech import SpeechEngine
        from .runtime import discover_llm
        from .terminal import require_audio
        config=settings()
        print(json.dumps({"version":__version__,"data_dir":str(home()),"models":SpeechEngine(config).readiness(),"local_llm":bool(discover_llm(config))},ensure_ascii=False,indent=2))
        try:
            print(require_audio().query_devices())
        except RuntimeError as error:
            print(str(error))
            return 1
    else:
        from .gui import main as desktop
        return desktop(
            args.device if args.command == "terminal" else None,
            preview=args.command == "preview",
            role={"operations": "operations", "care": "care"}.get(args.command, "community"),
            family=args.command == "terminal",
        )
    return 0


if __name__=="__main__":
    raise SystemExit(main())
