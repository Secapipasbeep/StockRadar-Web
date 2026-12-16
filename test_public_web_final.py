import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from public_web_final import (FLAGS, TARGET, PAGE_KEYS, ROW_KEYS, GitHub, git_blob, load, project, publish, render, validate)


def fixture():
    common=dict({k:False for k in FLAGS},orders_authorized=0,ranking_sha256='a'*64,asof='2026-12-16',universe=2)
    board=dict(common,status='DAILY_RESEARCH_BOARD',complete_primary=1,positive_proxy=1,rows=[
        dict(ticker='ZZZ',sector='Energia',session='',financial_end=None,primary_matches=0,status='DOCUMENTATION_INCOMPLETE',technical_context='UNAVAILABLE',investment_eligible=False,portfolio='PRIVATE_SENTINEL'),
        dict(ticker='AAPL',sector='Tecnologia',session='2026-12-15',financial_end='2026-09-26',primary_matches=4,status='REVIEW_POSITIVE_CASH_PROXY',technical_context='MIXED_UNADJUSTED',investment_eligible=False,quality_proxy='PRIVATE_SENTINEL')])
    valuation=dict(common,status='OPERATING_DCF_RESEARCH_ONLY',operating_scenarios=1,equity_scenarios=1,rows=[dict(ticker='AAPL',status='CONDITIONAL_EQUITY_SCENARIOS',investment_eligible=False,scenarios='PRIVATE_SENTINEL'),dict(ticker='ZZZ',status='EVIDENCE_OR_MODEL_REQUIRED',investment_eligible=False)])
    ops=dict(status='RESEARCH_ONLY',inconsistent=0,investment_alerts_authorized=0,ranking_sha256='a'*64,universe=2,utc='2026-12-16T11:00:00+00:00',cash_eur='PRIVATE_SENTINEL')
    return board,valuation,ops


def existing(raw):
    return dict(type='file',path='index.html',encoding='base64',sha=git_blob(raw),content=base64.b64encode(raw).decode())


class FakeGitHub:
    def __init__(self,old=None,**meta):
        self.old=old;self.calls=[];self.meta=dict(full_name=TARGET,private=False,default_branch='main',has_pages=True);self.meta.update(meta)
    def request(self,method,path,body=None,allow_missing=False):
        self.calls.append((method,path,body,allow_missing))
        if method=='GET':return self.meta if path=='' else self.old
        return {'content':{'path':'index.html','sha':git_blob(base64.b64decode(body['content']))}}


class PublicWebTests(unittest.TestCase):
    def page(self):return project(*fixture())
    def test_strict_projection_and_empty_date(self):
        p=self.page();self.assertEqual(set(p),PAGE_KEYS);self.assertEqual(set(p['rows'][0]),ROW_KEYS);self.assertEqual([x['ticker'] for x in p['rows']],['AAPL','ZZZ']);self.assertIsNone(p['rows'][1]['session']);self.assertNotIn('PRIVATE_SENTINEL',json.dumps(p));self.assertNotIn('PRIVATE_SENTINEL',render(p))
    def test_dark_static_html(self):
        h=render(self.page());self.assertIn('color-scheme:dark',h);self.assertIn('Nenhuma ordem autorizada',h);self.assertNotIn('<script',h);self.assertNotIn('https://',h);self.assertIn('stockradar-scan-utc',h)
    def test_unsafe_board(self):
        b,v,o=fixture();b['production_ready']=True;self.assertRaises(ValueError,project,b,v,o)
    def test_unsafe_valuation(self):
        b,v,o=fixture();v['rows'][0]['investment_eligible']=True;self.assertRaises(ValueError,project,b,v,o)
    def test_mixed_source(self):
        b,v,o=fixture();v['ranking_sha256']='b'*64;self.assertRaises(ValueError,project,b,v,o)
    def test_extra_public_field(self):
        p=self.page();p['rows'][0]['cash_eur']=1;self.assertRaises(ValueError,render,p)
    def test_bad_ticker(self):
        p=self.page();p['rows'][0]['ticker']='<script>';self.assertRaises(ValueError,validate,p)
    def test_wrong_aggregate(self):
        p=self.page();p['equity_scenarios']=0;self.assertRaises(ValueError,validate,p)
    def test_future_date(self):
        p=self.page();p['rows'][0]['session']='2026-12-17';self.assertRaises(ValueError,validate,p)
    def test_unknown_sector_is_not_copied(self):
        b,v,o=fixture();b['rows'][0]['sector']='PRIVATE_SENTINEL';self.assertEqual(project(b,v,o)['rows'][1]['sector'],'Outro')
    def test_duplicate_json_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'data.json';path.write_text('{"a":1,"a":2}');self.assertRaises(ValueError,load,path)
    def test_new_page_only_index(self):
        p=self.page();c=FakeGitHub();self.assertEqual(publish(p,c),'INDEX_COMMITTED_PAGES_PENDING');method,path,body,_=c.calls[-1];self.assertEqual((method,path),('PUT','/contents/index.html'));self.assertEqual(set(body),{'branch','message','content'});self.assertEqual(body['branch'],'main');self.assertEqual(base64.b64decode(body['content']),render(p).encode())
    def test_update_requires_sha(self):
        p=self.page();old=copy.deepcopy(p);old['scan_utc']='2026-12-16T10:00:00+00:00';c=FakeGitHub(existing(render(old).encode()));self.assertEqual(publish(p,c),'INDEX_COMMITTED_PAGES_PENDING');self.assertEqual(c.calls[-1][2]['sha'],c.old['sha'])
    def test_identical_no_write(self):
        p=self.page();c=FakeGitHub(existing(render(p).encode()));self.assertEqual(publish(p,c),'UNCHANGED');self.assertEqual(len(c.calls),2)
    def test_old_snapshot_no_write(self):
        p=self.page();old=copy.deepcopy(p);old['scan_utc']='2026-12-16T12:00:00+00:00';c=FakeGitHub(existing(render(old).encode()));self.assertEqual(publish(p,c),'OLDER_SNAPSHOT_SKIPPED');self.assertEqual(len(c.calls),2)
    def test_unmanaged_page_refused(self):
        c=FakeGitHub(existing(b'other content'));self.assertRaises(ValueError,publish,self.page(),c);self.assertEqual(len(c.calls),2)
    def test_wrong_destination_refused(self):
        for meta in ({'full_name':'Secapipasbeep/StockRadar-AI'},{'private':True},{'default_branch':'dev'},{'has_pages':False}):
            c=FakeGitHub(**meta);self.assertRaises(ValueError,publish,self.page(),c);self.assertEqual(len(c.calls),1)
    def test_corrupted_existing_file(self):
        old=existing(b'test');old['sha']='0'*40;c=FakeGitHub(old);self.assertRaises(ValueError,publish,self.page(),c)
    def test_missing_token_and_forbidden_endpoint(self):
        self.assertRaises(ValueError,GitHub,'');client=GitHub('example');self.assertRaises(ValueError,client.request,'PUT','/contents/private.json',{})
    def test_commit_confirmation(self):
        class Wrong(FakeGitHub):
            def request(self,method,path,body=None,allow_missing=False):
                result=super().request(method,path,body,allow_missing)
                if method=='PUT':result['content']['sha']='0'*40
                return result
        self.assertRaises(ValueError,publish,self.page(),Wrong())
    def test_workflow_scope(self):
        s=Path('.github/workflows/scanner.yml').read_text();job=s.split('  publish_research_web:',1)[1];self.assertIn("vars.STOCKRADAR_PUBLISH_WEB == 'true'",job);self.assertIn('persist-credentials: false',job);self.assertIn('path: public-research-view',job);self.assertIn('secrets.STOCKRADAR_WEB_TOKEN',job);self.assertNotIn('pages: write',job);self.assertIn('path: public-research-view/public.json',s);self.assertIn('research_public.html',s)

if __name__=='__main__':unittest.main()
