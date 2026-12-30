from io import BytesIO
import hashlib
import json
import unittest
from unittest.mock import patch

from scripts import benchmark_order as audit
from scripts import import_benchmarks as source
from scripts import benchmark_ranges as ranges


class OrderTests(unittest.TestCase):
    def test_refuses_shifted_partial_and_full_http_responses(self):
        for status,content,interval in [(206,b'123','bytes 1-3/6'),(206,b'12','bytes 0-2/6'),
                                        (200,b'123456','bytes 0-2/6')]:
            req=BytesIO(content)
            req.status=status
            req.getheader=lambda key: interval
            with patch.object(ranges,'urlopen',return_value=req),self.assertRaises(OSError):
                ranges.fetch('https://example.org',0,3,6,attempts=1)

    def test_range_reader_round_trip_with_unicode(self):
        data=json.dumps([{'text':'ü'*27},{'text':'β'}],ensure_ascii=False).encode()
        meta=dict(size=len(data),sha256=hashlib.sha256(data).hexdigest())
        with patch.object(ranges,'fetch',lambda url,start,stop,size:data[start:stop]):
            with ranges.Ranges('test',len(data),workers=3,block=5) as body:
                self.assertEqual(list(source.verified(body,meta)),json.loads(data))

    def record(self):
        return dict(question='q',test_input=list('abcdefghi'),test_output=['x']*9,
                    test_exe_results=[['x']*8 for _ in range(16)],
                    test_bool_table=[[True]*8 for _ in range(16)])

    def test_order_can_differ_at_equal_test_set(self):
        a=self.record()
        b=dict(a,test_input=list('bacdefghi'))
        self.assertEqual(source.project(a)['test_hash'],source.project(b)['test_hash'])
        self.assertNotEqual(audit.order_key(a),audit.order_key(b))
        self.assertEqual(audit.order_key(a),audit.order_key(dict(a,test_input=list('abcdefghj'))))
        self.assertNotEqual(audit.order_key(a),audit.order_key(dict(a,test_output=['y']*9)))

    def test_reduction_and_digest_required(self):
        rec=self.record()
        raw=json.dumps([rec]).encode()
        meta=dict(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw))
        reduced=[source.project(rec)]
        self.assertEqual(audit.verify(BytesIO(raw),meta,reduced),[audit.order_key(rec)])
        partition,keys=audit.reduce_and_check(BytesIO(raw),meta,'source')
        self.assertEqual(json.loads(partition)['tasks'],reduced)
        self.assertEqual(keys,[audit.order_key(rec)])
        with self.assertRaises(ValueError):
            audit.verify(BytesIO(raw),dict(meta,sha256='0'*64),reduced)
        with self.assertRaises(ValueError):
            audit.verify(BytesIO(raw),meta,[])
        with self.assertRaisesRegex(ValueError,'reduction'):
            audit.verify(BytesIO(raw),meta,[{}])

    def test_positions_for_exclusions(self):
        rec=self.record()
        rec['test_input'][0]='b'
        raw=json.dumps([rec]).encode()
        meta=dict(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw))
        self.assertEqual(audit.verify(BytesIO(raw),meta,[source.project(rec)]),[None])
