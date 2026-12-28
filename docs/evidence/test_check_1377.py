# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
import copy
import unittest
from check_1377 import ROOT, check, read, unique, check_reconnect


class EvidenceChecks(unittest.TestCase):
    def test_both_scopes(self):
        for name,enabled in [('default',False),('enabled',True)]:
            check(read(ROOT/(name+'.json')),enabled)

    def test_duplicate_keys(self):
        with self.assertRaises(ValueError):
            unique([('a',1),('a',2)])

    def test_tampered_fields(self):
        original=read(ROOT/'enabled.json')
        for path,value in [
            (('before','quota_occupied'),1),
            (('released','verifier_accepted'),False),
            (('released','node'),'LEASED'),
            (('released','epoch'),4),
            (('released','remaining_leases'),0),
            (('original_author_credit',),2),
            (('other_granted',),False),
            (('control_preserved',),False),
            (('peer',),'status=LEASED'),
            (('overflow',),'INSTANCE_BUSY'),
        ]:
            with self.subTest(path=path),self.assertRaises(ValueError):
                doc=copy.deepcopy(original)
                row=doc['trials'][0]
                for part in path[:-1]:row=row[part]
                row[path[-1]]=value
                check(doc,True)

    def test_duplicate_run(self):
        doc=read(ROOT/'enabled.json')
        doc['trials'][1]=doc['trials'][0].copy()
        doc['trials'][1]['trial']=2
        with self.assertRaises(ValueError):
            check(doc,True)

    def test_cannot_count_dropped_run(self):
        doc=read(ROOT/'default.json')
        doc['trials'].pop()
        with self.assertRaises(ValueError):
            check(doc,False)

    def test_real_binding_required(self):
        src=read(ROOT/'enabled.json')
        for path,value in [
            (('private_read_denied','peer'),0),
            (('return_denied','sibling'),0),
            (('replay','job'),'0'*24),
            (('settled','version'),True),
            (('before','binding','epoch'),False),
            (('initial','node'),'1'*24),
            (('job_rows',),2),
            (('control_post','owner'),'2'*24),
            (('pending_after_grant','submission'),'3'*24),
            (('return_jobs',),[]),
            (('terminal_occupied',),True),
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                target=copy.deepcopy(src)
                row=target['trials'][0]
                for key in path[:-1]: row=row[key]
                row[path[-1]]=value
                check(target,True)

    def test_duplicate_job_with_different_time(self):
        doc=read(ROOT/'enabled.json')
        doc['trials'][1].update({k:v for k,v in doc['trials'][0].items()
                                 if k not in ('trial','started','ended')})
        with self.assertRaises(ValueError):
            check(doc,True)

    def test_same_account_rejected(self):
        doc=read(ROOT/'enabled.json')
        for row in doc['trials']:
            row['roles']['peer']=row['roles']['submitter']
        with self.assertRaises(ValueError):
            check(doc,True)

    def test_wrong_reconnection(self):
        doc=read(ROOT/'reconnect.json')
        check_reconnect(doc)
        for key in ('owner_lookup','settled','replay'):
            corrupt=copy.deepcopy(doc)
            corrupt[key]['agent']='0'*24
            with self.assertRaises(ValueError):
                check_reconnect(corrupt)

    def test_same_instance_not_sibling(self):
        doc=read(ROOT/'enabled.json')
        for row in doc['trials']:
            row['registered_agents'][1]=row['registered_agents'][0]
        with self.assertRaises(ValueError):
            check(doc,True)
