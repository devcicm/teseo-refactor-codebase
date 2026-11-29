import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from evidence_graph import validate

KINDS = ['REQUIREMENT', 'DECISION', 'SEGMENT', 'CHANGE', 'TEST', 'RESULT', 'EVIDENCE']

def chain(linked_evidence=True):
    nodes=[{'id':str(i),'kind':name} for i,name in enumerate(KINDS)]
    for i in [3,4,5]:nodes[i]['commit']='1'*40
    nodes[6]['source']='tests/test.py:20';nodes[6]['sha256']='a'*64
    edges=[{'from':str(i),'to':str(i+1)} for i in range(6 if linked_evidence else 5)]
    return {'version':'teseo-evidence-v2.5','nodes':nodes,'edges':edges}

class GraphTests(unittest.TestCase):
    def test_dangling_edge_blocked(self):
        d={'version':'teseo-evidence-v2.5','nodes':[{'id':'r','kind':'REQUIREMENT'}],
           'edges':[{'from':'r','to':'unknown'}]}
        self.assertEqual(validate(d)['status'],'BLOCKED')
    def test_graph_warning_without_hash(self):
        d={'version':'teseo-evidence-v2.5','nodes':[{'id':'e','kind':'EVIDENCE','source':'log'}], 'edges':[]}
        self.assertEqual(validate(d)['status'],'BLOCKED')
    def test_graph_with_valid_minimum(self):
        self.assertEqual(validate(chain())['status'],'VERIFIED')
    def test_isolated_evidence_is_only_partial(self):
        # Well formed fields prove nothing about provenance: nothing cites this evidence.
        d={'version':'teseo-evidence-v2.5','nodes':[{'id':'e','kind':'EVIDENCE','source':'log','sha256':'a'*64}],
           'edges':[]}
        out=validate(d)
        self.assertEqual(out['status'],'PARTIAL')
        self.assertIn('ISOLATED_NODE:e',out['warnings'])
    def test_evidence_nobody_cites_is_only_partial(self):
        # Every other link of the chain is intact; the uncited evidence still
        # keeps the graph away from VERIFIED.
        out=validate(chain(linked_evidence=False))
        self.assertEqual(out['status'],'PARTIAL')
        self.assertEqual(out['warnings'],['ISOLATED_NODE:6'])
    def test_malformed_documents_are_rejected(self):
        for d in ([], {'version':'teseo-evidence-v2.5','nodes':['x'],'edges':[]},
                  {'version':'teseo-evidence-v2.5','nodes':chain()['nodes'],'edges':[{'from':0}]}):
            with self.subTest(repr=d),self.assertRaises(ValueError):validate(d)

if __name__=='__main__':unittest.main()
