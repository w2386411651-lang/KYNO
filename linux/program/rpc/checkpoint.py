
from pathlib import Path
import hashlib,json,subprocess,sys

def main():
    q=json.loads(sys.stdin.buffer.read(32769))
    raw=Path(q['root'])
    assert raw.is_absolute() and '..' not in raw.parts
    assert not any(p.is_symlink() for p in [raw,*raw.parents])
    root=raw.resolve(strict=True)
    assert str(root)==q['root']
    def path(rel):
        r=Path(rel)
        assert not r.is_absolute() and '..' not in r.parts
        p=root/r
        assert not any(x.is_symlink() for x in [p,*p.parents])
        assert p.resolve().is_relative_to(root)
        return p
    def blob(rel):
        p=path(rel)
        assert p.is_file() and p.stat().st_size<=8*1024**2
        return p.read_bytes()
    def sha(b):return hashlib.sha256(b).hexdigest()
    marker='work/checkpoint/manifest.json'
    if not path(marker).exists():
        assert q['action']=='status'
        print(json.dumps({'supported':False,'root':str(root)}));return
    assert sha(blob(q['identity_path']))==q['identity_sha256'],'task_identity_changed'
    mraw=blob(marker);m=json.loads(mraw)
    assert m['schema']=='kyno.af3.candidate-checkpoint.v1'
    assert m.get('same_task_same_output') is True
    craw=blob('contract.public.json');c=json.loads(craw)
    assert sha(craw)==m['contract_sha256'] and c['server_root']==str(root)
    files=m['files']
    assert isinstance(files,dict) and 1<=len(files)<=32
    api='work/checkpoint/checkpoint_ops.py'
    assert api in files
    for rel,h in files.items():assert sha(blob(rel))==h,'checkpoint_code_changed'
    binding={'root':str(root),'contract_sha256':sha(craw),'manifest_sha256':sha(mraw)}
    action=q['action'];assert action in ['status','pause','resume']
    if action!='status':
        assert q['expected']==binding,'checkpoint_binding_changed'
    command=[sys.executable,'-I','-B',str(path(api))]
    def invoke(op):
        p=subprocess.run(command+[op,str(root)],capture_output=True,text=True,timeout=90)
        assert p.returncode==0,'checkpoint_operation_rejected'
        assert len(p.stdout)<1024**2
        return json.loads(p.stdout)
    if action!='status':invoke(action)
    state=invoke('status')
    seeds=c['seeds'];samples=c['samples_per_seed'];reuse=c.get('reused_unique_models',0)
    assert isinstance(seeds,list) and len(seeds)>0 and len(set(seeds))==len(seeds)
    assert type(samples) is int and samples>0 and type(reuse) is int and reuse>=0
    print(json.dumps({'supported':True,**binding,'status':state,
        'new_candidates':len(c['inputs']),'models_per_candidate':len(seeds)*samples,
        'reused_models':reuse}))
try:main()
except Exception:
    print(json.dumps({'error':'checkpoint_unavailable_or_changed'}));sys.exit(2)
