"""Emit a standard, uncompressed Win32 .res for the Workbench launcher."""
from pathlib import Path
from struct import pack, unpack_from
def align(buf):
    return buf + bytes(-len(buf) % 4)
def utf16(s):
    return (s+'\0').encode('utf-16le')
def entry(kind, name, blob, flags=0x1030, lang=0x409):
    return pack('<IIHHHHIHHII', len(blob), 32, 0xffff, kind, 0xffff, name,
                0, flags, lang, 0, 0) + align(blob)
res=entry(0,0,b'',0,0)
ico=Path('source/workbench.ico').read_bytes()
count=unpack_from('<H',ico,4)[0]
group=ico[:6]
for idx in range(count):
    offset=6+16*idx
    length,pos=unpack_from('<II',ico,offset+8)
    payload=ico[pos:pos+length]
    assert len(payload)==length
    res+=entry(3,idx+1,payload,0x1010)
    group+=ico[offset:offset+12]+pack('<H',idx+1)
res+=entry(14,1,group)
def section(key,value=b'',children=(),text=True):
    head=align(pack('<HHH',0,len(value)//(2 if text else 1),int(text))+utf16(key))
    block=align(head+value)+b''.join(align(child) for child in children)
    return pack('<H',len(block))+block[2:]
fixed=pack('<13I',0xFEEF04BD,0x10000,0x60000,0x50000,0x60000,0x50000,0x3f,0,0x40004,1,0,0,0)
info=dict(FileDescription='BD Email Workbench',FileVersion='6.0.5',InternalName='Workbench',
          OriginalFilename='Workbench.exe',ProductName='BD Email Workbench',ProductVersion='6.0.5')
strings=section('040904B0',children=[section(k,utf16(v)) for k,v in info.items()])
language=section('Translation',pack('<HH',0x409,1200),text=False)
res+=entry(16,1,section('VS_VERSION_INFO',fixed,[section('StringFileInfo',children=[strings]),
    section('VarFileInfo',children=[language])],text=False))
manifest=b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<assemblyIdentity version="6.0.5.0" processorArchitecture="amd64" name="Workbench.Launcher" type="win32"/>
<trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
<security><requestedPrivileges><requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security>
</trustInfo>
</assembly>'''
res+=entry(24,1,manifest)
Path('build/workbench.res').write_bytes(res)
