import os
from pathlib import Path

import pytest

from community_butler.native import prepare_qt


@pytest.mark.skipif(os.name!='nt',reason='Windows DLL bootstrap')
def test_qt_uses_windows_icu_with_unsuffixed_entry_points():
    first=prepare_qt()
    assert Path(first).resolve()==(Path(os.environ['WINDIR'])/'System32/icuuc.dll').resolve()
    assert prepare_qt()==first
    from PySide6.QtCore import QLocale
    assert QLocale('zh_CN').name()=='zh_CN'
