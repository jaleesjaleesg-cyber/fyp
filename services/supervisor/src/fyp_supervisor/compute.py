"""Backend-independent model inventory; conservative native execution planning.

Estimates are admission guidance, never an offload or context guarantee. The
worker's ready frame supplies measured weight placement. Auto may retry the same model on
CPU, reporting why; explicit GPU never silently falls back.
"""
from fyp_contracts.models import ComputeSettings
GIB=1024**3

def settings(store):
    return ComputeSettings(mode=store.setting('compute_mode'),gpu_layers=int(store.setting('gpu_layers')),
                           context_tokens=int(store.setting('context_tokens')),device=store.setting('compute_device'),
                           idle_unload_minutes=int(store.setting('idle_unload_minutes'))).model_dump(mode='json')

def plan(config,hardware,backend,record=None):
    devices=backend.get('devices',[]) if backend.get('gpu_offload') and backend.get('cuda_compiled') else []
    device=next((d for d in devices if config['device']=='auto' or d['id']==config['device']),None)
    reserve=GIB+max(512*1024**2,config['context_tokens']*128*1024)
    weights=record['bytes'] if record else 0
    metadata=(record or {}).get('metadata',{})
    layers=metadata.get(metadata.get('general.architecture','')+'.block_count',0)
    count=layers+1 if isinstance(layers,int) and layers>0 else 0
    maximum=metadata.get(metadata.get('general.architecture','')+'.context_length')
    if isinstance(maximum,int) and config['context_tokens']>maximum:raise ValueError(f'This model declares a {maximum}-token context limit; reduce the context setting')
    requested=config['gpu_layers']
    reason='Processor selected by you' if config['mode']=='cpu' or requested==0 else 'No compatible CUDA device is available to this native build'
    selected=0;missing=False
    if config['mode']!='cpu' and requested!=0 and device:
        room=max(0,device['free_bytes']-reserve)
        if not record:selected=requested;reason='CUDA device detected; allocation is checked when loading a model'
        elif requested==-1:
            if weights<=room:selected=-1
            elif count:selected=min(count-1,int(room/max(weights,1)*count))
            else:missing=True;reason='Insufficient free VRAM and layer metadata is unavailable; select a manual layer count or CPU'
        else:selected=min(requested,count) if count else requested
        # Unknown layer count: never estimate more than the whole model.
        estimated=weights*(1 if selected==-1 or not count else min(1,selected/count))
        if selected and estimated>room:
            if config['mode']=='gpu':raise ValueError('Requested GPU layers exceed estimated free VRAM; reduce layers or context size')
            selected=0;reason='Requested GPU layers exceed estimated free VRAM; using CPU for the same model'
        elif selected:reason='CUDA allocation estimated; actual offload is reported after the model loads'
        elif record and room<weights and not missing:
            reason='Free VRAM cannot accommodate an estimated layer and context reserve'+('' if config['mode']=='gpu' else '; using CPU')
    if config['mode']=='gpu' and not selected:raise ValueError(reason+'; explicit GPU mode cannot fall back')
    # Unknown layer split: the safe host estimate is the whole model.
    host_weights=weights*(0 if selected==-1 else 1 if not count else max(0,1-selected/count))
    available=hardware['memory_available_bytes']
    if record and available and host_weights+512*1024**2>available*0.9:
        raise ValueError('Estimated processor allocation exceeds available system RAM; free memory or choose a smaller quantization')
    return {'compute':'gpu' if selected else 'cpu','gpu_layers':selected,'context_tokens':config['context_tokens'],
            'device':device['id'] if selected and device else 'auto','reason':reason,
            'estimated_host_weights_bytes':int(host_weights),'gpu_reserve_bytes':reserve,'estimate_only':True}
