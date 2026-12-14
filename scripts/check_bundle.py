"""Fail a Windows build if the bundled ICU ABI does not satisfy its consumers."""
import os
import argparse
from pathlib import Path
import pefile

parser = argparse.ArgumentParser()
parser.add_argument('--bundle', type=Path, default=Path(__file__).resolve().parents[1]/'dist/CommunityButler')
root=parser.parse_args().bundle/'_internal'
assert root.is_dir(), root
assert not list(root.rglob('icuuc.dll')), 'Do not bundle a replacement for Windows ICU'
assert not list(root.rglob('icudt78.dll')), 'Unrelated Poppler ICU data was bundled'
system=Path(os.environ['WINDIR'])/'System32'
consumers=[]
for file in root.rglob('*'):
    if file.suffix.lower() not in ('.dll','.pyd'):continue
    pe=pefile.PE(str(file),fast_load=True)
    pe.parse_data_directories(directories=[1,13])
    for directory in ('DIRECTORY_ENTRY_IMPORT','DIRECTORY_ENTRY_DELAY_IMPORT'):
        for dependency in getattr(pe,directory,[]):
            name=dependency.dll.decode()
            if not name.lower().startswith('icu'):continue
            target=system/name
            assert target.is_file(), f'{file} needs unbundled {name}'
            with pefile.PE(str(target)) as library:
                exports={symbol.name for symbol in library.DIRECTORY_ENTRY_EXPORT.symbols if symbol.name}
            required={symbol.name for symbol in dependency.imports if symbol.name}
            assert not required-exports, f'{file}: {name} missing {required-exports}'
            consumers.append(str(file.relative_to(root)))
    pe.close()
assert any('Qt6Core' in consumer for consumer in consumers), 'Qt ICU import was not checked'
print('Native ICU imports verified against Windows system DLLs:',consumers)
