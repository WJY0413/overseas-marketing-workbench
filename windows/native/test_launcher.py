"""Run the actual x64 PE with mocked Win32 imports. No Windows runtime or app code executes."""
from pathlib import Path
from struct import pack, unpack
from hashlib import sha256
from io import BytesIO
import sys, pefile, unicorn as u
from unicorn.x86_const import UC_X86_REG_RSP as RSP,UC_X86_REG_RCX as RCX,UC_X86_REG_RDX as RDX,UC_X86_REG_R8 as R8,UC_X86_REG_R9 as R9,UC_X86_REG_RAX as RAX
from contextlib import closing
base=Path(sys.argv[1])
p=pefile.PE(str(base/'Workbench.exe'))
raw=p.get_memory_mapped_image()
addr=p.OPTIONAL_HEADER.ImageBase
root='D:\\软件 测试\\Workbench 6.0\\'
exe=root+'Workbench.exe'
interpreter=root+'runtime\\pythonw.exe'
entry=root+'desktop.py'
manifest=root+'app.sha256'
command=f'"{interpreter}" -I -B -X utf8 "{entry}"'
def run(case,expected):
    m=u.Uc(u.UC_ARCH_X86,u.UC_MODE_64)
    m.mem_map(addr,p.OPTIONAL_HEADER.SizeOfImage)
    m.mem_write(addr,raw)
    stack=0x500000
    m.mem_map(stack,0x40000)
    m.reg_write(RSP,stack+0x40000-8)
    hooks=0x1000000
    m.mem_map(hooks,0x1000)
    handlers={}
    for module in p.DIRECTORY_ENTRY_IMPORT:
        for imp in module.imports:
            fn=hooks+16*len(handlers)
            m.mem_write(imp.address,pack('<Q',fn))
            m.mem_write(fn,b'\xc3')
            handlers[fn]=imp.name.decode()
    def readstr(a):
        buf=bytes(m.mem_read(a,2048))
        for n in range(0,len(buf),2):
            if buf[n:n+2] == b'\x00\x00': return buf[:n].decode('utf-16le')
        raise AssertionError('not terminated')
    def putstr(a,text): m.mem_write(a,(text+'\x00').encode('utf-16le'))
    def putptr(a,n): m.mem_write(a,pack('<Q',n))
    def arg(n): return unpack('<Q',m.mem_read(m.reg_read(RSP)+n*8,8))[0]
    results=[]
    files={entry:(base/'desktop.py').read_bytes(), manifest:(base/'app.sha256').read_bytes()}
    if case in ('bad-manifest','bad-entry','silent-error'):
        files[manifest if case=='bad-manifest' else entry]+=b'CHANGED'
    if case in ('missing-entry','missing-manifest'):
        del files[entry if case=='missing-entry' else manifest]
    stream=None
    digest=None
    def hook(m,ins,size,ctx):
        nonlocal stream,digest
        a,b,c,d=[m.reg_read(x) for x in (RCX,RDX,R8,R9)]
        name=handlers[ins]
        ret=1
        if name.startswith('BCrypt'):ret=0
        if name=='GetModuleFileNameW':
            putstr(b,exe)
            ret=len(exe)
        elif name=='GetEnvironmentVariableW':
            assert readstr(a)=='WORKBENCH_START_IN_TRAY'
            ret=0
            if case=='silent-error':
                putstr(b,'1')
                ret=1
        elif name=='lstrcpyW':
            putstr(a,readstr(b))
            ret=a
        elif name=='lstrcatW':
            putstr(a,readstr(a)+readstr(b))
            ret=a
        elif name=='CreateFileW':
            target=readstr(a)
            assert target in (manifest,entry),target
            assert b==0x80000000 and c==1 and arg(5)==3
            if target not in files:ret=0xffffffffffffffff
            else:
                stream=BytesIO(files[target])
                ret=3
        elif name=='ReadFile':
            assert a==3 and c==65536
            data=stream.read(c)
            if data:m.mem_write(b,data)
            m.mem_write(d,pack('<I',len(data)))
            if case=='read-failed':ret=0
        elif name=='BCryptOpenAlgorithmProvider':
            assert readstr(b)=='SHA256', readstr(b)
            putptr(a,4)
            if case=='provider-failed':ret=0xc0000001
        elif name=='BCryptCreateHash':
            assert a==4 and c==0 and d==0
            digest=sha256()
            putptr(b,5)
        elif name=='BCryptHashData':
            assert a==5
            digest.update(m.mem_read(b,c))
        elif name=='BCryptFinishHash':
            assert a==5 and c==32
            m.mem_write(b,digest.digest())
        elif name=='CreateProcessW':
            assert readstr(a)==interpreter and readstr(b)==command,(readstr(a),readstr(b))
            assert readstr(arg(8))==root and arg(6)==0x08000000
            results.append('launch')
            m.mem_write(arg(10),pack('<QQII',6,7,8,9))
            if case=='spawn-failed':ret=0
        elif name=='WaitForSingleObject':
            assert a==6
            ret=0
        elif name=='GetExitCodeProcess':
            m.mem_write(b,pack('<I',2 if case=='child-failed' else 12 if case=='already-reported' else 0))
        elif name=='MessageBoxW':
            assert 'Workbench' in readstr(c)
            results.append('error')
        elif name=='ExitProcess':
            results.append(a)
            m.emu_stop()
        else:assert name in ('CloseHandle','BCryptDestroyHash','BCryptCloseAlgorithmProvider'),name
        m.reg_write(RAX,ret)
    m.hook_add(u.UC_HOOK_CODE,hook,begin=hooks,end=hooks+0xfff)
    m.emu_start(addr+p.OPTIONAL_HEADER.AddressOfEntryPoint,0,count=50000)
    assert results==expected,(case,results,expected)
    print('PASS',case,results)
run('valid',['launch',0])
run('silent-error',[1])
for case in ['bad-entry','bad-manifest','missing-entry','missing-manifest','read-failed','provider-failed']:
    run(case,['error',1])
for case in ['spawn-failed','child-failed']:
    run(case,['launch','error',1])
run('already-reported',['launch',12])
