"""Build the per-release inventory once, before compiling the matching launcher."""
from pathlib import Path
import sys,hashlib
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
from desktop import program_files,verify_program
with (root/'app.sha256').open('w',encoding='utf-8',newline='\n') as out:
    for path in sorted(program_files(root)):
        with path.open('rb') as f:
            checksum=hashlib.file_digest(f,'sha256').hexdigest()
        out.write(f'{checksum}  {path.relative_to(root).as_posix()}\n')
verify_program(root)
