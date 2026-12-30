from io import BytesIO
from hashlib import sha256
import json
import unittest
from scripts import model_import as source


class ImportTests(unittest.TestCase):
    def record(self):
        return dict(question='Given foo bar, return yes please.',code_generation_prompt='test\n3 9\n5',
                    example_input=['foo\tbar'],example_output=['yes'],test_input=['3 9','foo bar','3','33'],
                    test_output=['5','yes','9','5'])

    def test_token_boundaries_order_and_example_equality(self):
        x=source.screen(self.record(),4)
        self.assertEqual(x['examples'],[1])
        self.assertEqual(x['pairs'],[1])
        self.assertEqual(x['prompt'],[0,2])
        self.assertEqual(x['question'],[])
        r=self.record()
        r['code_generation_prompt']='5 given 3 9'
        self.assertEqual(source.screen(r,4)['prompt'],[2])
        r.pop('code_generation_prompt')
        self.assertIsNone(source.screen(r,4)['prompt'])

    def test_sparse_reduction_and_corruption_rejection(self):
        r=self.record()
        r.update(test_exe_results=[r['test_output']]*16,test_bool_table=[[True]*4]*16)
        body=json.dumps([r]).encode()
        meta=dict(size=len(body),sha256=sha256(body).hexdigest())
        projected=source.reduce(BytesIO(body),meta)
        self.assertNotIn('foo',json.dumps(projected))
        self.assertEqual(projected[0]['data']['partitions'][0],[0,0,0,0])
        with self.assertRaises(ValueError):
            source.reduce(BytesIO(body),dict(meta,sha256='a'*64))

    def test_list(self):
        self.assertEqual({m:len(source.manifest(m)) for m in source.MODELS},
                         dict.fromkeys(source.MODELS,16))

    def test_only_the_verified_whole_objects_preceding_a_known_zero_tail_survive(self):
        prefix=b'[{"a":1},{"test_input":["unfinished'
        raw=prefix+b'\0'*25
        meta=dict(size=len(raw),sha256=sha256(raw).hexdigest())
        def decode(data,count=1,offset=len(prefix)):
            return list(source.verified_prefix(BytesIO(data),meta,count,offset))
        self.assertEqual(decode(raw),[{'a':1}])
        for bad in (raw[:-1],raw[:-1]+b'x',raw.replace(b'1',b'2')):
            with self.assertRaises(ValueError):
                decode(bad)
        with self.assertRaises(ValueError):
            decode(raw,count=2)
        with self.assertRaises(ValueError):
            list(source.src.verified(BytesIO(raw),meta))
