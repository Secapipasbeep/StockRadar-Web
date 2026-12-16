"""Publish an explicitly allowlisted, static research view to a separate repository.

The publishing job never sends a ranking, financial archive, portfolio, source
file or arbitrary HTML to the external repository. It renders a validated
public projection and updates exactly main:index.html via GitHub's Contents API.
"""
import argparse
import base64
import hashlib
import json
import os
import re
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

TARGET = 'Secapipasbeep/StockRadar-Web'
BRANCH = 'main'
SITE = 'https://secapipasbeep.github.io/StockRadar-Web/'
API = 'https://api.github.com/repos/' + TARGET
LIMIT = 250_000
FLAGS = ('investment_eligible', 'accounting_verified', 'valuation_certified',
         'strategy_validated', 'production_ready')
SECTORS = frozenset(('Automóvel','Comunicações','Consumo','Energia','Finanças',
                     'Imobiliário','Industria','Indústria','Materiais','Saúde',
                     'Semicondutores','Tecnologia','Utilities','Outro'))
REVIEW = {'DOCUMENTATION_INCOMPLETE':'Documentação incompleta',
          'HISTORICAL_CONFLICT_REVIEW':'Conflitos por rever',
          'REVIEW_POSITIVE_CASH_PROXY':'Indicador de caixa positivo',
          'REVIEW_WEAK_CASH_OR_EARNINGS':'Caixa ou resultados fracos',
          'SECTOR_SPECIFIC_MODEL_REQUIRED':'Modelo setorial necessário',
          'EVIDENCE_STALE_OR_INCOMPATIBLE':'Evidência insuficiente ou antiga'}
TREND = {'MIXED_UNADJUSTED':'Misto','NEGATIVE_UNADJUSTED':'Negativo',
         'POSITIVE_UNADJUSTED':'Positivo','UNAVAILABLE':'Indisponível'}
VALUATION = {'CONDITIONAL_EQUITY_SCENARIOS':'Cenários por ação',
             'CONDITIONAL_ENTERPRISE_SCENARIOS_ONLY':'Cenários operacionais',
             'EVIDENCE_OR_MODEL_REQUIRED':'Evidência ou modelo em falta'}
ROW_KEYS = {'ticker','sector','session','financial_end','primary_matches','status','technical_context','valuation_status'}
PAGE_KEYS = {'schema','scan_utc','asof','universe','complete_primary','positive_proxy','operating_scenarios','equity_scenarios','rows'}
STAMP = re.compile(rb'<meta name="stockradar-scan-utc" content="([0-9T:.+Z-]+)">')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def parse_date(value):
    require(isinstance(value,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',value), 'invalid date')
    return date.fromisoformat(value)


def parse_stamp(value):
    require(isinstance(value,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00',value), 'invalid UTC timestamp')
    return datetime.fromisoformat(value)


def guarded(report):
    require(all(report.get(k) is False for k in FLAGS) and type(report.get('orders_authorized')) is int and report['orders_authorized']==0, 'not a research-only report')


def load(path):
    path=Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 10_000_000, 'invalid input file')
    def pairs(items):
        d={}
        for k,v in items:
            require(k not in d,'duplicate JSON key')
            d[k]=v
        return d
    return json.loads(path.read_text(encoding='utf-8'),object_pairs_hook=pairs,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON constant')))


def validate(page):
    require(isinstance(page,dict) and set(page)==PAGE_KEYS and type(page['schema']) is int and page['schema']==1, 'unexpected public schema')
    cutoff=parse_date(page['asof'])
    require(parse_stamp(page['scan_utc']).date()==cutoff,'scan date mismatch')
    n=page['universe']; require(integer(n,1,1000),'invalid universe')
    require(isinstance(page['rows'],list) and len(page['rows'])==n,'invalid row inventory')
    for key in ('complete_primary','positive_proxy','operating_scenarios','equity_scenarios'):
        require(integer(page[key],0,n),'invalid public aggregate')
    seen=set()
    for row in page['rows']:
        require(isinstance(row,dict) and set(row)==ROW_KEYS,'unexpected public row fields')
        ticker=row['ticker']; require(isinstance(ticker,str) and re.fullmatch(r'[A-Z0-9][A-Z0-9.\-]{0,14}',ticker) and ticker not in seen,'invalid or duplicate ticker');seen.add(ticker)
        require(row['sector'] in SECTORS and row['status'] in REVIEW and row['technical_context'] in TREND and row['valuation_status'] in VALUATION,'invalid public label')
        require(integer(row['primary_matches'],0,4),'invalid primary match count')
        for key in ('session','financial_end'):
            if row[key] is not None: require(parse_date(row[key])<=cutoff,'future source date')
        if row['valuation_status']!='EVIDENCE_OR_MODEL_REQUIRED': require(row['primary_matches']==4,'valuation without primary evidence')
    require([r['ticker'] for r in page['rows']]==sorted(seen),'rows not sorted alphabetically')
    require(sum(r['primary_matches']==4 for r in page['rows'])==page['complete_primary'],'primary aggregate mismatch')
    require(sum(r['status']=='REVIEW_POSITIVE_CASH_PROXY' for r in page['rows'])==page['positive_proxy'],'cash aggregate mismatch')
    require(sum(r['valuation_status']!='EVIDENCE_OR_MODEL_REQUIRED' for r in page['rows'])==page['operating_scenarios'],'operating aggregate mismatch')
    require(sum(r['valuation_status']=='CONDITIONAL_EQUITY_SCENARIOS' for r in page['rows'])==page['equity_scenarios'],'equity aggregate mismatch')
    return page


def project(board, valuation, ops):
    guarded(board);guarded(valuation)
    require(board.get('status')=='DAILY_RESEARCH_BOARD' and valuation.get('status')=='OPERATING_DCF_RESEARCH_ONLY' and ops.get('status')=='RESEARCH_ONLY' and ops.get('inconsistent')==0 and ops.get('investment_alerts_authorized')==0,'source status mismatch')
    require(board['ranking_sha256']==valuation['ranking_sha256']==ops['ranking_sha256'] and board['asof']==valuation['asof'] and board['universe']==valuation['universe']==ops['universe'],'source identity mismatch')
    vmap={v['ticker']:v for v in valuation['rows']}
    require(len(vmap)==len(valuation['rows'])==board['universe']==len(board['rows']),'source inventory mismatch')
    rows=[]
    for r in board['rows']:
        v=vmap[r['ticker']]
        require(r.get('investment_eligible') is False and v.get('investment_eligible') is False,'source eligibility mismatch')
        row={k:r[k] for k in ROW_KEYS-{'valuation_status'}}
        row['sector']=row['sector'] if row['sector'] in SECTORS else 'Outro'
        for key in ('session','financial_end'):
            if row[key]=='': row[key]=None
        row['valuation_status']=v['status'];rows.append(row)
    return validate(dict(schema=1,scan_utc=ops['utc'],asof=board['asof'],universe=board['universe'],complete_primary=board['complete_primary'],positive_proxy=board['positive_proxy'],operating_scenarios=valuation['operating_scenarios'],equity_scenarios=valuation['equity_scenarios'],rows=sorted(rows,key=lambda r:r['ticker'])))


def render(page):
    p=validate(page)
    e=lambda v: escape(str(v) if v is not None else '—')
    tiles=''.join(f'<div class="tile"><small>{name}</small><strong>{e(p[key])}</strong></div>' for name,key in [('Empresas monitorizadas','universe'),('TTM reconciliado numericamente','complete_primary'),('Cenários DCF operacionais','operating_scenarios'),('Cenários DCF por ação','equity_scenarios')])
    rows=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in (r['ticker'],r['sector'],r['session'],r['financial_end'],str(r['primary_matches'])+'/4',REVIEW[r['status']],TREND[r['technical_context']],VALUATION[r['valuation_status']]))+'</tr>' for r in p['rows'])
    return f'''<!doctype html><html lang="pt-PT"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="stockradar-scan-utc" content="{e(p['scan_utc'])}"><title>StockRadar AI PRO | Investigação</title><style>
:root{{color-scheme:dark;--bg:#0b1220;--panel:#131e30;--text:#e5edf7;--muted:#aabbd0;--line:#304258;--blue:#7dd3fc;--warn:#f5ca79}}*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}}main{{max-width:1450px;margin:auto;padding:24px}}h1{{font-size:28px;margin:0 0 4px}}h2{{font-size:19px}}p{{margin:6px 0}}small{{color:var(--muted)}}section{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px;margin:16px 0}}.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}}.tile{{padding:14px;background:#192538;border:1px solid var(--line);border-radius:10px}}.tile strong{{display:block;font-size:26px;color:var(--blue)}}.notice{{color:var(--warn)}}.scroll{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{padding:10px;text-align:left;border-bottom:1px solid var(--line)}}th{{color:var(--blue);background:#192538}}tr:nth-child(even){{background:#172337}}td:first-child{{font-weight:700;white-space:nowrap}}@media(max-width:600px){{main{{padding:12px}}section{{padding:12px}}h1{{font-size:23px}}.stats{{grid-template-columns:repeat(2,minmax(0,1fr))}}.tile strong{{font-size:22px}}}}
</style></head><body><main><h1>StockRadar AI PRO</h1><p><small>Vista pública de investigação · Atualização do scanner: {e(p['scan_utc'])} UTC</small></p><section><strong class="notice">Investigação experimental · Nenhuma ordem autorizada</strong><p>Os resultados são condicionais. As correspondências numéricas não constituem certificação financeira. A data de cada série está identificada; não pressupõe disponibilidade da última sessão.</p></section><div class="stats">{tiles}</div><section><h2>Cobertura documental e contexto técnico</h2><p><small>Ordem alfabética. Tendência do scanner não ajustada; não constitui sinal de investimento. Sem preços, valores de DCF, dados pessoais ou dados da carteira.</small></p><div class="scroll"><table><thead><tr><th>Empresa</th><th>Setor</th><th>Sessão</th><th>TTM até</th><th>Primária</th><th>Revisão</th><th>Contexto técnico</th><th>Avaliação</th></tr></thead><tbody>{rows}</tbody></table></div></section><p><small>Se a atualização automática falhar, a página conserva a última data publicada.</small></p></main></body></html>'''


def git_blob(data):
    return hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class GitHub:
    def __init__(self,token):
        require(isinstance(token,str) and bool(token.strip()),'STOCKRADAR_WEB_TOKEN missing')
        self.token=token;self.opener=build_opener(NoRedirect())
    def request(self,method,path,body=None,allow_missing=False):
        require((method,path) in {('GET',''),('GET','/contents/index.html?ref=main'),('PUT','/contents/index.html')},'API path not allowed')
        req=Request(API+path, data=None if body is None else json.dumps(body).encode(),method=method,headers={'Accept':'application/vnd.github+json','Authorization':'Bearer '+self.token,'X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json','User-Agent':'StockRadar-public-web'})
        try:
            with self.opener.open(req,timeout=30) as resp:
                raw=resp.read(2_000_001);require(len(raw)<=2_000_000,'API response too large');return json.loads(raw)
        except HTTPError as exc:
            if allow_missing and exc.code==404:return None
            raise ValueError(f'GitHub API {method}: HTTP {exc.code}') from None
        except URLError:
            raise ValueError('GitHub API connection failed') from None


def publish(page,client):
    raw=render(page).encode('utf-8');require(len(raw)<=LIMIT,'public page too large')
    repo=client.request('GET','')
    require(repo.get('full_name','').casefold()==TARGET.casefold() and repo.get('private') is False and repo.get('default_branch')==BRANCH and repo.get('has_pages') is True,'wrong repository, branch or Pages disabled')
    old=client.request('GET','/contents/index.html?ref=main',allow_missing=True)
    body={'message':'Update StockRadar public research view','branch':BRANCH,'content':base64.b64encode(raw).decode('ascii')}
    if old is not None:
        require(old.get('type')=='file' and old.get('path')=='index.html' and old.get('encoding')=='base64' and isinstance(old.get('sha'),str),'invalid existing index')
        prior=base64.b64decode(''.join(old['content'].split()),validate=True)
        require(git_blob(prior)==old['sha'],'existing blob hash mismatch')
        if prior==raw:return 'UNCHANGED'
        stamps=STAMP.findall(prior)
        require(len(stamps)==1,'existing index is not managed by StockRadar; inspect manually')
        if parse_stamp(stamps[0].decode('ascii'))>parse_stamp(page['scan_utc']):return 'OLDER_SNAPSHOT_SKIPPED'
        body['sha']=old['sha']
    result=client.request('PUT','/contents/index.html',body)
    require(result['content']['path']=='index.html' and result['content']['sha']==git_blob(raw),'published content hash mismatch')
    return 'INDEX_COMMITTED_PAGES_PENDING'


def main():
    ap=argparse.ArgumentParser();sub=ap.add_subparsers(dest='command',required=True)
    b=sub.add_parser('build');b.add_argument('--root',default='.');b.add_argument('--out',default='public-research-view');b.add_argument('--preview',default='research_public.html')
    p=sub.add_parser('publish');p.add_argument('--input',default='public-research-view/public.json')
    args=ap.parse_args()
    if args.command=='build':
        root=Path(args.root);page=project(load(root/'decision_final.json'),load(root/'valuation_universe_final.json'),load(root/'operations_v42.json'))
        out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
        require(not out.is_symlink() and set(x.name for x in out.iterdir())<= {'public.json'},'unexpected public artifact inventory')
        (out/'public.json').write_text(json.dumps(page,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        Path(args.preview).write_text(render(page),encoding='utf-8')
        print('PUBLIC_PROJECTION_VALIDATED',page['universe'])
    else:
        path=Path(args.input);require(path.name=='public.json' and not path.parent.is_symlink() and set(x.name for x in path.parent.iterdir())=={'public.json'},'unexpected public artifact inventory')
        page=validate(load(path));status=publish(page,GitHub(os.environ.get('STOCKRADAR_WEB_TOKEN')))
        print(status,SITE)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f:f.write(f'### StockRadar Web\n\nEstado: `{status}`\n\n[Dashboard]({SITE}) — confirmar publicação no repositório público.\n')


if __name__=='__main__':main()
