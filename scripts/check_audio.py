"""Native, user-operated audio diagnosis. Recording remains in memory only."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from community_butler.native import prepare_qt
prepare_qt()

import json
import io
import wave
import threading
from datetime import datetime
import numpy as np
import sounddevice as sd
from PySide6.QtCore import QObject, Signal, QTimer
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QLabel, QComboBox,
                             QPushButton, QTextEdit)
from community_butler.config import home, settings
from community_butler.dialogue import addressed, question
from community_butler.speech import SpeechEngine
from community_butler.gui import STYLE, load_fonts
from community_butler.audio_capture import diagnostic_clips


class Signals(QObject):
    finished = Signal(object)
    error = Signal(str)


class AudioCheck(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('社区管家 · 声音对照检测 v2')
        self.resize(760, 700)
        self.busy = False
        self.samples = None
        self.engine = None
        self.signals = Signals(self)
        self.signals.finished.connect(self.finished)
        self.signals.error.connect(self.failed)
        layout = QVBoxLayout(self)
        note = QLabel('本次只需点击第 2 项录音，再点击第 4 项对照检测。请按平时的语速和停顿说话。\n'
                      '请先关闭旧检测窗口和正在收音的球体。只有点击“录音”才会采集声音。\n'
                      '录音只保存在内存，不存音频文件、不写入成员记忆。检测结果会保存在本机数据目录。')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.inputs, self.outputs = QComboBox(), QComboBox()
        devices, apis = sd.query_devices(), sd.query_hostapis()
        for combo, kind, selected in ((self.inputs,'input',sd.default.device[0]),
                                      (self.outputs,'output',sd.default.device[1])):
            for index, device in enumerate(devices):
                if device['max_'+kind+'_channels']:
                    combo.addItem(f"{device['name']} · {apis[device['hostapi']]['name']}", index)
                    if index == selected: combo.setCurrentIndex(combo.count()-1)
        layout.addWidget(QLabel('麦克风（可切换为你实际使用的耳机或 USB 麦克风）'))
        layout.addWidget(self.inputs)
        layout.addWidget(QLabel('扬声器 / 耳机'))
        layout.addWidget(self.outputs)
        self.buttons = []
        for title, handler in [('1. 播放测试提示音',self.tone),
                               ('2. 录音 8 秒：请说“小刘，你是谁，今天能帮我做什么吗？”',self.record),
                               ('3. 回听刚才的录音',self.replay),
                               ('4. 对比自动截句，并播放合成语音',self.analyze)]:
            button=QPushButton(title);button.clicked.connect(handler)
            self.buttons.append(button);layout.addWidget(button)
        self.status=QLabel('准备就绪。点击第 2 项录音，再点击第 4 项即可。')
        self.status.setWordWrap(True);layout.addWidget(self.status)
        self.result=QTextEdit();self.result.setReadOnly(True);layout.addWidget(self.result)
        self.timer=QTimer(self);self.timer.timeout.connect(self.tick)
        self.seconds=0

    def launch(self, fn, message):
        if self.busy:return
        self.busy=True
        for control in self.buttons+[self.inputs,self.outputs]:control.setEnabled(False)
        self.status.setText(message)
        def work():
            try:self.signals.finished.emit(fn())
            except Exception as e:self.signals.error.emit(str(e))
        threading.Thread(target=work,daemon=True).start()

    def finished(self,result):
        self.timer.stop();self.busy=False
        for control in self.buttons+[self.inputs,self.outputs]:control.setEnabled(True)
        self.status.setText(result.get('message','检测完成'))
        if 'samples' in result:
            self.samples=result['samples']
            self.result.setPlainText(f"录音峰值：{float(np.max(np.abs(self.samples))):.4f}\n"
                                     f"平均能量：{float(np.sqrt(np.mean(self.samples**2))):.4f}\n"
                                     '请回听：若听不清自己的声音，请切换麦克风再录。')
        if 'report' in result:
            report=result['report']
            self.result.setPlainText(json.dumps(report,ensure_ascii=False,indent=2))
            try:
                (home()/'audio-diagnostic.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            except OSError as e:self.status.setText('识别完成，但无法保存检测结果：'+str(e))

    def failed(self,message):
        self.finished({'message':'检测失败：'+message})

    def tone(self):
        output=self.outputs.currentData()
        def play():
            t=np.arange(22050)/44100
            audio=(0.08*np.sin(2*np.pi*660*t)*np.sin(np.pi*np.arange(len(t))/len(t))**2).astype(np.float32)
            sd.play(audio,44100,device=output);sd.wait()
            return {'message':'提示音已播放。若听不见，请切换上方扬声器，并检查 Windows 音量。'}
        self.launch(play,'正在播放测试提示音…')

    def record(self):
        device=self.inputs.currentData()
        self.seconds=8
        def capture():
            samples=sd.rec(8*16000,samplerate=16000,channels=1,dtype='float32',device=device)
            sd.wait()
            return {'samples':samples[:,0].copy(),'message':'录音完成。点击“回听”，再检查实际识别结果。'}
        self.launch(capture,'正在录音，请现在说话。还剩 8 秒。');self.timer.start(1000)

    def tick(self):
        self.seconds=max(0,self.seconds-1)
        self.status.setText(f'正在录音，请现在说话。还剩 {self.seconds} 秒。')

    def replay(self):
        if self.samples is None:self.status.setText('请先录音。');return
        output=self.outputs.currentData();samples=self.samples.copy()
        def play():
            sd.play(samples,16000,device=output);sd.wait()
            return {'message':'回听完成。能清楚听见自己时，再点击“检查实际识别结果”。'}
        self.launch(play,'正在回听录音…')

    def analyze(self):
        if self.samples is None:self.status.setText('请先录音。');return
        samples=self.samples.copy()
        microphone=self.inputs.currentText();speaker=self.outputs.currentText()
        output_device=self.outputs.currentData()
        def check():
            if self.engine is None:self.engine=SpeechEngine(settings())
            utterances=self.engine.analyze(samples)
            stream=self.engine.asr.create_stream()
            stream.accept_waveform(16000,samples);self.engine.asr.decode_stream(stream)
            comparisons=[]
            for silence in (8,14):
                clips=diagnostic_clips(samples, silence_frames=silence)
                comparisons.append({'停顿截断秒':silence/10,'片段数':len(clips),
                    '片段':[{'时长秒':round(len(clip)/16000,2),
                             '识别':[{'文字':u.text,'称呼和问题同时出现':addressed(u.text) and question(u.text)}
                                     for u in self.engine.analyze(clip)]} for clip in clips]})
            report={'检测时间':datetime.now().isoformat(timespec='seconds'),
                    '检测版本':2,
                    '麦克风':microphone,'扬声器':speaker,
                    '峰值':round(float(np.max(np.abs(samples))),5),
                    '平均能量':round(float(np.sqrt(np.mean(samples**2))),5),
                    '整段识别结果':stream.result.text,
                    '终端分段识别结果':[{'文字':u.text,'识别到小刘称呼':addressed(u.text),
                                          '识别到问题':question(u.text),'重叠讲话':u.overlap,
                                          '长度秒':round(u.end-u.start,2)} for u in utterances],
                    '自动截句对照':comparisons,
                    '提示':'0.8 秒是现有球体的规则；1.4 秒只用于对照，尚未改变运行程序。此检测不会修改成员记录。'}
            try:
                raw=self.engine.synthesize('声音检测完成，我可以通过这个扬声器说话。')
                with wave.open(io.BytesIO(raw)) as source:
                    rate=source.getframerate()
                    audio=np.frombuffer(source.readframes(source.getnframes()),dtype='<i2').astype(np.float32)/32768
                sd.play(audio,rate,device=output_device);sd.wait()
                report['合成语音播放调用']='成功；是否实际听见需本人确认'
            except Exception as error:
                report['合成语音播放调用']='失败：'+str(error)
            return {'report':report,'message':'检测完成。结果已显示，下方文字仅供管理员排查。'}
        self.launch(check,'正在加载模型并识别，首次可能需要约半分钟…')

    def closeEvent(self,event):
        if self.busy:
            self.status.setText('请等待当前检测结束再关闭。');event.ignore();return
        self.samples=None;event.accept()


if __name__=='__main__':
    app=QApplication(sys.argv);load_fonts();app.setStyleSheet(STYLE)
    window=AudioCheck();window.show();sys.exit(app.exec())
