"""Pydantic is the schema authority; JSON/TypeScript are generated projections."""
import argparse
import inspect
import json
from pathlib import Path
from fyp_contracts import models

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--check',action='store_true');args=parser.parse_args()
    definitions={}; names=[]
    for name, cls in inspect.getmembers(models,inspect.isclass):
        if issubclass(cls,models.Record) and cls is not models.Record:
            schema=cls.model_json_schema(ref_template='#/$defs/{model}')
            definitions.update(schema.pop('$defs',{}));definitions[name]=schema;names.append(name)
    schema={'$schema':'https://json-schema.org/draft/2020-12/schema','title':'FypContracts','type':'object',
            'properties':{name:{'$ref':'#/$defs/'+name} for name in names},'additionalProperties':False,'$defs':definitions}
    data=json.dumps(schema,indent=2,sort_keys=True)+'\n';target=Path(__file__).resolve().parents[1]/'packages/contracts/schema.json'
    if args.check:
        if not target.exists() or target.read_text()!=data:raise SystemExit('Contract projection stale: run export_contracts.py and npm run contracts')
    else:target.write_text(data)

if __name__=='__main__':main()
