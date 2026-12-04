"""Product-owned GGUF inspection and local content-addressed model resolution."""
import hashlib,json,re,struct
from pathlib import Path
DIGEST=re.compile(r'sha256:[a-f0-9]{64}\Z')
# ggml type id -> (elements per block, bytes per block). Derived from the vendored
# vendor/llama.cpp/ggml/src/ggml.c type_traits (blck_size, type_size) and the
# ggml.h enum, by compiling them against ggml-common.h. Removed/unused ids are absent.
GGML_TYPES={0:(1,4),1:(1,2),2:(32,18),3:(32,20),6:(32,22),7:(32,24),8:(32,34),9:(32,36),
    10:(256,84),11:(256,110),12:(256,144),13:(256,176),14:(256,210),15:(256,292),16:(256,66),
    17:(256,74),18:(256,98),19:(256,50),20:(32,18),21:(256,110),22:(256,82),23:(256,136),
    24:(1,1),25:(1,2),26:(1,4),27:(1,8),28:(1,8),29:(256,56),30:(1,2),34:(256,54),35:(256,66),
    39:(32,17),40:(64,36),41:(128,18),42:(64,18),43:(1,1)}

def blob_path(root,digest):
    if not isinstance(digest,str) or not DIGEST.fullmatch(digest):raise ValueError('Invalid model blob digest')
    path=Path(root)/'blobs'/digest.replace(':','-')
    if path.is_symlink():raise ValueError('Model blob symlinks are refused')
    return path

def gguf_metadata(path,cancel=None):
    """Read bounded GGUF v2/v3 metadata/descriptors, never execute model code."""
    path=Path(path);size=path.stat().st_size
    with path.open('rb') as source:
        def read(n):
            if cancel and cancel():raise ValueError('GGUF inspection cancelled')
            if source.tell()+n>64*1024*1024:raise ValueError('GGUF metadata exceeds the 64 MiB inspection limit')
            data=source.read(n)
            if len(data)!=n:raise ValueError('Truncated GGUF file')
            return data
        def integer(fmt):return struct.unpack('<'+fmt,read(struct.calcsize(fmt)))[0]
        def string(keep=True):
            n=integer('Q')
            if n>16*1024*1024 or source.tell()+n>size or source.tell()+n>64*1024*1024:raise ValueError('Invalid GGUF string length')
            if keep:return read(n).decode('utf-8',errors='strict')
            source.seek(n,1)
        def value(kind,keep=False,depth=0):
            if depth>8:raise ValueError('Nested GGUF metadata exceeds limit')
            formats={0:'B',1:'b',2:'H',3:'h',4:'I',5:'i',6:'f',7:'?',10:'Q',11:'q',12:'d'}
            if kind in formats:return integer(formats[kind])
            if kind==8:return string(keep)
            if kind==9:
                subtype,count=integer('I'),integer('Q')
                if count>2_000_000:raise ValueError('GGUF metadata array exceeds limit')
                for _ in range(count):value(subtype,False,depth+1)
                return None
            raise ValueError('Unsupported GGUF metadata type')
        if read(4)!=b'GGUF':raise ValueError('Not a GGUF model')
        version=integer('I');tensors,pairs=integer('Q'),integer('Q')
        if version not in (2,3) or not 1<=tensors<=1_000_000 or pairs>100_000:raise ValueError('Invalid GGUF header')
        metadata={}
        for _ in range(pairs):
            key=string();kind=integer('I')
            keep=key in {'general.architecture','general.name','general.file_type','general.alignment'} or key.endswith(('.context_length','.block_count'))
            item=value(kind,keep)
            if keep:metadata[key]=item
        spans=[]
        for _ in range(tensors):
            string(False);dimensions=integer('I')
            if not 1<=dimensions<=4:raise ValueError('Invalid GGUF tensor dimensions')
            shape=[integer('Q') for _ in range(dimensions)]
            if 0 in shape:raise ValueError('Invalid GGUF tensor shape')
            kind=integer('I');offset=integer('Q')
            if kind not in GGML_TYPES:raise ValueError(f'Unsupported GGUF tensor type {kind}; this native backend cannot load it')
            block,width=GGML_TYPES[kind];elements=1
            for n in shape:elements*=n
            # Same rule as the vendored gguf.cpp: rows must hold whole blocks.
            if shape[0]%block:raise ValueError('Invalid GGUF tensor shape for its type')
            spans.append((offset,elements//block*width))
        alignment=metadata.get('general.alignment',32)
        if not isinstance(alignment,int) or alignment<1 or alignment>4096 or alignment&(alignment-1):raise ValueError('Invalid GGUF alignment')
        start=(source.tell()+alignment-1)//alignment*alignment
        if any(start+offset>=size for offset,_ in spans):raise ValueError('GGUF tensor data is missing')
        if any(start+offset+length>size for offset,length in spans):raise ValueError('GGUF tensor data is incomplete (file is truncated)')
        if not isinstance(metadata.get('general.architecture'),str):raise ValueError('GGUF architecture is missing')
        return {'format':'gguf','gguf_version':version,'tensor_count':tensors,**metadata}

def manifest_paths(root):
    """(host, namespace, repository, tag, path) for every manifest, one symlink policy for all callers.

    A symlink anywhere between the store and the manifest hides it; ancestors above the store are not inspected.
    """
    root=Path(root);found=[]
    for folder in ('manifests','manifests-v2'):
        base=root/folder
        if base.is_symlink() or not base.is_dir():continue
        for path in sorted(base.glob('*/*/*/*')):
            rel=path.relative_to(base).parts
            if path.name.startswith('.') or any(base.joinpath(*rel[:i]).is_symlink() for i in range(1,len(rel)+1)) or not path.is_file():continue
            found.append((*rel,path))
    return found

def installed_records(root):
    records={}
    for _,namespace,repository,tag,path in manifest_paths(root):
        try:
            if path.stat().st_size>1024*1024:continue
            data=json.loads(path.read_bytes())
            weights=[b for b in data['layers'] if b.get('mediaType') in {'application/vnd.ollama.image.model','application/vnd.fyp.gguf'}]
            if len(weights)!=1:continue
            blob=weights[0];file=blob_path(root,blob['digest'])
            if not file.is_file() or file.stat().st_size!=blob['size']:continue
            name=repository+':'+tag if namespace=='library' else namespace+'/'+repository+':'+tag
            records[name]={'name':name,'path':file,'sha256':blob['digest'].split(':')[1],'bytes':blob['size']}
        except (OSError,ValueError,KeyError,TypeError):continue
    return records

def checked_record(root,name,cancel=None):
    record=installed_records(root).get(name)
    if record is None:raise ValueError('Model is not installed or is incomplete')
    digest=hashlib.sha256()
    with record['path'].open('rb') as source:
        for block in iter(lambda:source.read(4*1024*1024),b''):
            if cancel and cancel():raise ValueError('Model validation cancelled')
            digest.update(block)
    if digest.hexdigest()!=record['sha256']:raise ValueError('Model failed integrity verification; repair it before use')
    record['metadata']=gguf_metadata(record['path'],cancel)
    return record


def package_gguf(folder,cancel=None):
    """Validated directory package from the engineering bundle format.

    Exactly one GGUF weight file plus bounded ancillary files. Never extract an
    archive or load model-provided Python. Bare GGUF imports need no manifest.
    """
    from pathlib import PurePosixPath
    import os,stat
    folder=Path(folder);manifest=folder/'model.json'
    if folder.is_symlink() or manifest.is_symlink() or manifest.stat().st_size>1024*1024:raise ValueError('Invalid package manifest')
    with manifest.open('rb') as source:raw=source.read(1024*1024+1)
    if len(raw)>1024*1024:raise ValueError('Package manifest exceeds supported size')
    data=json.loads(raw)
    if not isinstance(data,dict):raise ValueError('Invalid package manifest')
    if data.get('schema_version')!=1 or data.get('format')!='gguf':raise ValueError('Package must declare schema_version 1 and GGUF format')
    files=data.get('files');seen=set();weights=[]
    if not isinstance(files,list) or not 1<=len(files)<=64:raise ValueError('Invalid package file list')
    for item in files:
        if not isinstance(item,dict):raise ValueError('Invalid package artifact descriptor')
        relative=item.get('path','')
        if not isinstance(relative,str):raise ValueError('Unsafe package path')
        parts=PurePosixPath(relative)
        if not relative or parts.is_absolute() or any(p in {'','..','.'} for p in relative.split('/')) or '\\' in relative or ':' in relative or relative in seen:raise ValueError('Unsafe package path')
        seen.add(relative)
        if type(item.get('size')) is not int or item['size']<=0 or not isinstance(item.get('sha256'),str) or not re.fullmatch('[a-f0-9]{64}',item['sha256']):raise ValueError('Invalid package artifact descriptor')
        current=folder
        for part in parts.parts:
            current=current/part
            if current.is_symlink():raise ValueError('Package symlinks are refused')
        if not current.is_file() or current.stat().st_size!=item['size']:raise ValueError('Missing or incomplete package artifact')
        if current.suffix.lower()!='.gguf' and item['size']>1024*1024:raise ValueError('Ancillary package file exceeds supported size')
        digest=hashlib.sha256()
        with current.open('rb') as source:
            for block in iter(lambda:source.read(4*1024*1024),b''):
                if cancel and cancel():raise ValueError('Package validation cancelled')
                digest.update(block)
        if digest.hexdigest()!=item['sha256']:raise ValueError('Package artifact failed integrity verification')
        if current.suffix.lower()=='.gguf':weights.append((current,item['sha256']))
    if len(weights)!=1:raise ValueError('Package must contain exactly one GGUF model')
    gguf_metadata(weights[0][0],cancel);return weights[0]
