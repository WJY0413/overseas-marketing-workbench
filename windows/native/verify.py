"""Check PE headers, resources, imports, expected SHA256 values and launch path."""
from pathlib import Path
import sys, hashlib, pefile
manifest = Path(sys.argv[1])
exe = Path(sys.argv[2])
raw = exe.read_bytes()
p = pefile.PE(data=raw)
assert p.FILE_HEADER.Machine == 0x8664 and p.OPTIONAL_HEADER.Subsystem == 2
apis = {d.dll.upper(): {i.name for i in d.imports} for d in p.DIRECTORY_ENTRY_IMPORT}
assert set(apis) == {b'KERNEL32.DLL', b'USER32.DLL', b'BCRYPT.DLL'}, apis
assert {b'BCryptOpenAlgorithmProvider', b'BCryptCreateHash', b'BCryptHashData', b'BCryptFinishHash', b'BCryptDestroyHash', b'BCryptCloseAlgorithmProvider'} == apis[b'BCRYPT.DLL']
assert {b'CreateProcessW', b'CreateFileW', b'ReadFile'} <= apis[b'KERNEL32.DLL']
assert {r.id for r in p.DIRECTORY_ENTRY_RESOURCE.entries} == {3,14,16,24}
assert p.FileInfo[0][0].StringTable[0].entries[b'ProductVersion'] == b'6.0.3'
assert b'asInvoker' in raw
for value in ['runtime\\pythonw.exe','desktop.py"', 'app.sha256',' -I -B -X utf8 ']:
    assert value.encode('utf-16le') in raw, value
for src in [manifest, manifest.with_name('desktop.py')]:
    assert hashlib.sha256(src.read_bytes()).digest() in raw, src
print(exe.name,hashlib.sha256(raw).hexdigest(),len(raw),'bytes. GUI amd64 launcher verified.')
