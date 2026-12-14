"""Trace the actual local terminal/server path; no raw audio is persisted."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from community_butler.native import prepare_qt
prepare_qt()
import base64
import json
import queue
import threading
import time
from datetime import datetime
import numpy as np
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtCore import QTimer
from community_butler.config import home, settings
from community_butler.client import API, load_device
from community_butler.speech import SpeechEngine, read_wav
from community_butler.dialogue import addressed, question
from community_butler.gui import load_fonts, STYLE
from community_butler import terminal


class Trace:
    def __init__(self):
        self.path=home()/'terminal-diagnostic.json'
        self.lock=threading.Lock()
        self.events=[]
        self.clips=queue.Queue(maxsize=2)
        threading.Thread(target=self.analyze,daemon=True).start()

    def record(self,event,**details):
        with self.lock:
            self.events.append({'time':datetime.now().isoformat(timespec='seconds'),'event':event,**details})
            self.events=self.events[-80:]
            tmp=self.path.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.events,ensure_ascii=False,indent=2),encoding='utf-8')
            tmp.replace(self.path)

    def analyze(self):
        engine=None
        while True:
            event_id,raw=self.clips.get()
            try:
                if engine is None:engine=SpeechEngine(settings())
                samples=read_wav(raw)
                utterances=engine.analyze(samples)
                self.record('local_check_of_sent_audio',event_id=event_id,
                            utterances=[{'text':u.text,'addressed':addressed(u.text),'question':question(u.text),
                                         'overlap':u.overlap,'duration':round(u.end-u.start,2)} for u in utterances])
            except Exception as e:self.record('local_check_error',error=str(e))
            finally:self.clips.task_done()


def main():
    app=QApplication(sys.argv);load_fonts();app.setStyleSheet(STYLE)
    trace=Trace()
    configs=sorted((home()/'devices').glob('*.device.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    if not configs:
        QMessageBox.warning(None,'运行跟踪','请先在社区端登记这台电脑。');return 1
    config=load_device(configs[0])
    # This diagnostic is only intended for the local server already being tested.
    if config['server_url'] not in ('http://127.0.0.1:8765','http://localhost:8765'):
        QMessageBox.warning(None,'运行跟踪','最新配置不是默认本机后台，请使用管理工作台检查远程终端。');return 1
    trace.record('started',server_url=config['server_url'],input_device=config.get('input_device'),
                 output_device=config.get('output_device'),energy_threshold=config.get('energy_threshold',.008))

    class TracedAPI(API):
        def call(self,method,path,data=None,timeout=12):
            event_id=(data or {}).get('event_id')
            if path=='/v1/turn':
                raw=base64.b64decode(data['audio_b64']);samples=read_wav(raw)
                trace.record('sent_audio',event_id=event_id,seconds=round(len(samples)/16000,2),
                             rms=round(float(np.sqrt(np.mean(samples*samples))),5))
            started=time.monotonic()
            try:result=super().call(method,path,data,timeout)
            except Exception as e:
                trace.record('request_failed',path=path,error=str(e));raise
            if path not in ('/v1/ping',):
                trace.record('server_result',path=path,event_id=event_id,
                             status=result.get('status'),has_reply=bool(result.get('response_id')),
                             has_audio=bool(result.get('audio_b64')),seconds=round(time.monotonic()-started,2))
            if path=='/v1/turn':
                try:trace.clips.put_nowait((event_id,raw))
                except queue.Full:trace.record('local_check_queue_full')
            return result

    original_play,original_wait=terminal.sd.play,terminal.sd.wait
    def play(data,rate,*args,**kwargs):
        trace.record('play_called',rate=rate,seconds=round(len(data)/rate,2),peak=round(float(np.max(np.abs(data))),5))
        return original_play(data,rate,*args,**kwargs)
    def wait(*args,**kwargs):
        result=original_wait(*args,**kwargs);trace.record('play_finished');return result
    terminal.API=TracedAPI;terminal.sd.play=play;terminal.sd.wait=wait
    window=terminal.OrbWindow(config)
    window.setWindowTitle('社区管家 · 运行跟踪')
    window.worker.state.connect(lambda state:trace.record('state',state=state))
    window.worker.problem.connect(lambda message:trace.record('problem',message=message))
    window.show()
    trace.record('window_opened')
    # Keep the trace session bounded; user may close it sooner with Esc.
    QTimer.singleShot(180000,window.close)
    return app.exec()


if __name__=='__main__':sys.exit(main())
