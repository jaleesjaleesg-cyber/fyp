"""A structurally valid tiny GGUF for import validation, never inference."""
import struct

def tiny_gguf(name='Test model',shape=(1,),kind=0,data=None):
    """One tensor of `shape` and ggml type `kind` (0 = F32); `data` defaults to exactly the bytes it needs."""
    def string(value):
        data=value.encode();return struct.pack('<Q',len(data))+data
    raw=b'GGUF'+struct.pack('<IQQ',3,1,2)
    for key,value in [('general.architecture','qwen3'),('general.name',name)]:raw+=string(key)+struct.pack('<I',8)+string(value)
    raw+=string('test.weight')+struct.pack('<I',len(shape))+b''.join(struct.pack('<Q',n) for n in shape)+struct.pack('<IQ',kind,0)
    if data is None:
        elements=1
        for n in shape:elements*=n
        data=struct.pack('<f',1.0)*elements if kind==0 else b''
    raw+=b'\0'*((-len(raw))%32)+data
    return raw
