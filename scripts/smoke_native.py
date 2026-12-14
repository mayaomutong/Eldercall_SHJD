"""Require successful Qt window creation, not just a still-running error dialog."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time


def main(executable):
    root=Path(__file__).resolve().parents[1]
    executable=executable.resolve()
    run=root/'.runtime'/f'native-{time.time_ns()}'
    windows=Path(os.environ['WINDIR'])
    polluted=next((p for p in os.get_exec_path() if 'poppler' in p.lower() and (Path(p)/'icuuc.dll').exists()),None)
    report=[]
    for mode in ('clean','inherited-path'):
        folder=run/mode
        folder.mkdir(parents=True)
        env={k:v for k,v in os.environ.items()
             if not k.upper().startswith(('PYTHON','QT_','PYSIDE','QML','_PYI')) and k.upper()!='VIRTUAL_ENV'}
        env['BUTLER_HOME']=str(folder)
        env['QT_QPA_PLATFORM']='windows'
        env['PYTHONIOENCODING']='utf-8'  # Captured diagnostic output, independent of the console code page.
        if mode=='clean':
            env['PATH']=os.pathsep.join(map(str,[windows/'System32',windows]))
        elif polluted:
            env['PATH']=polluted+os.pathsep+env.get('PATH','')
        with (folder/'process.log').open('wb') as log:
            process=subprocess.Popen([str(executable),'doctor','--output',str(folder/'window.png')],
                cwd=folder,env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                process.wait(timeout=40)
            except subprocess.TimeoutExpired:
                process.kill();process.wait(timeout=5)
                raise AssertionError('Qt diagnostic hung (possibly an error dialog): '+str(folder))
        assert process.returncode==0, f'Native startup failed: {folder}'
        text='\n'.join(file.read_text(encoding='utf-8') for file in
                      (folder/'application.log',folder/'process.log') if file.exists())
        entry=next(json.loads(line) for line in text.splitlines() if line.startswith('{"qt_version"'))
        assert entry['qt_platform']=='windows', entry
        assert entry['native_window_created'], entry
        assert Path(entry['icu_library']).resolve()==(windows/'System32/icuuc.dll').resolve(),entry
        assert (folder/'window.png').stat().st_size>1000
        entry.update(mode=mode,screenshot=str(folder/'window.png'),polluted_path_tested=bool(polluted) if mode!='clean' else False)
        report.append(entry)
    (root/'.runtime/native-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--executable',type=Path,default=Path('dist/CommunityButler/CommunityButler.exe'))
    main(parser.parse_args().executable)
