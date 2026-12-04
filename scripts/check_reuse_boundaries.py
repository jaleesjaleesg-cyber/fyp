"""Fail on whole-application integration in production source; allow data/library reuse."""
from pathlib import Path
import ast,hashlib,json,re,sys
ROOT=Path(__file__).resolve().parents[1]
BANNED_IMPORTS=('openjarvis','ollama','openclaw','deepseek_harness','experiments')
BANNED_LITERALS={'/api/chat','/api/create','/api/generate','ollama serve','openclaw','deepseek-harness'}

def check(root=ROOT):
    findings=[];count=0
    for base in ['services/supervisor/src','packages/contracts/src']:
        for path in (root/base).rglob('*.py'):
            count+=1;tree=ast.parse(path.read_text())
            for node in ast.walk(tree):
                modules=[]
                if isinstance(node,ast.Import):modules=[name.name for name in node.names]
                if isinstance(node,ast.ImportFrom):modules=[node.module or '']
                for module in modules:
                    if module.split('.')[0] in BANNED_IMPORTS:findings.append(f'{path.relative_to(root)}:{node.lineno}: external application import {module}')
                if isinstance(node,ast.Constant) and isinstance(node.value,str) and node.value in BANNED_LITERALS:
                    findings.append(f'{path.relative_to(root)}:{node.lineno}: whole-application protocol/executable {node.value}')
    for name in ['vendor/llama.cpp/app','vendor/llama.cpp/tools/server','vendor/llama.cpp/common','vendor/deepseek-acp/apps','vendor/deepseek-acp/packages/cordis','vendor/deepseek-acp/packages/agent']:
        if (root/name).exists():findings.append(name+': upstream application code must not be vendored as a runtime')
    acp_prov=root/'vendor/deepseek-acp/provenance.json'
    if acp_prov.exists():
        prov=json.loads(acp_prov.read_text())
        for rel,expected in prov.get('unmodified_files',{}).items():
            target=root/'vendor/deepseek-acp'/rel
            if not target.exists():findings.append(f'vendor/deepseek-acp/{rel}: missing provenance file')
            elif hashlib.sha256(target.read_bytes()).hexdigest()!=expected:findings.append(f'vendor/deepseek-acp/{rel}: sha256 mismatch against provenance.json')
    else:
        findings.append('vendor/deepseek-acp/provenance.json: missing DeepSeek ACP provenance manifest')
    cmake=(root/'services/inference/CMakeLists.txt').read_text()
    for option in ['LLAMA_BUILD_APP','LLAMA_BUILD_SERVER','LLAMA_BUILD_TOOLS','LLAMA_BUILD_COMMON','LLAMA_CONNECT','LLAMA_SUBPROCESS','GGML_RPC']:
        if not re.search(r'set\('+option+r' OFF\b',cmake):findings.append('Native application/network feature not explicitly disabled: '+option)
    return {'production_python_files':count,'findings':findings,'passed':not findings}
if __name__=='__main__':
    result=check();print(json.dumps(result,indent=2));sys.exit(0 if result['passed'] else 1)
