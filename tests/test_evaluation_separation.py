import io
import json
from pathlib import Path
import sys
import unittest
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from evaluate_models import evaluate


class EvaluationSeparationTests(unittest.TestCase):
    def transport(self, *, weak_model=False, auth_broken=False):
        def request(connection, path, payload=None, token=True, **kwargs):
            if not token and not auth_broken:
                raise urllib.error.HTTPError('http://fixture', 401, 'unauthorized', {}, None)
            if path == '/health':
                result = {'location': 'remote_colab'}
            elif path == '/v1/models':
                result = {'data': [{'id': 'fixture:model'}]}
            elif payload.get('model') != 'fixture:model' or 'options' in payload or payload.get('max_tokens', 0) > 4096:
                raise urllib.error.HTTPError('http://fixture', 400, 'denied', {}, None)
            elif payload.get('stream'):
                return io.BytesIO(b'data: {"choices":[{"delta":{"content":"API_MODEL_OK"}}]}\n\ndata: [DONE]\n\n')
            elif payload.get('tools'):
                messages = payload['messages']
                if messages[-1]['role'] == 'tool':
                    value = messages[-1]['content'].strip().removeprefix('marker=')
                    message = {'role': 'assistant', 'content': value}
                else:
                    path = messages[-1]['content'].removeprefix('Read ').split(' and return')[0]
                    message = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'fixture-call',
                        'type': 'function', 'function': {'name': 'file_read', 'arguments': json.dumps({'path': path})}}]}
                result = {'choices': [{'message': message}]}
            else:
                result = {'choices': [{'message': {'content': 'wrong answer' if weak_model else 'API_MODEL_OK'}}]}
            return io.BytesIO(json.dumps(result).encode())
        return request

    def test_weak_model_does_not_fail_correct_application_contracts(self):
        report = evaluate({'model': 'fixture:model'}, self.transport(weak_model=True))
        self.assertTrue(report['application_contract_passed'])
        self.assertFalse(report['model_capability_passed'])

    def test_strong_model_cannot_hide_broken_application_contract(self):
        report = evaluate({'model': 'fixture:model'}, self.transport(auth_broken=True))
        self.assertFalse(report['application_contract_passed'])
        self.assertTrue(report['model_capability_passed'])


if __name__ == '__main__':
    unittest.main()
