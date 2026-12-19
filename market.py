"""行情接入与原子快照。代码格式 sh600000 / sz000001。"""
import json, os, re, time, random, tempfile
import concurrent.futures as futures
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'data'
INDEX = 'sh000300'
CN = timezone(timedelta(hours=8))
PAT = r'(?:sh(?:60[0135]|688)\d{3}|sz(?:00[0123]|30[012])\d{3})'

def now():
    return datetime.now(CN)

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as fp:
        json.dump(data, fp, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    os.replace(fp.name, path)

def load(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default

def fetch(url):
    for n in range(3):
        try:
            with urlopen(Request(url, headers={'User-Agent':'Mozilla/5.0'}), timeout=10) as resp:
                return json.loads(resp.read().decode('utf8'))
        except Exception as exc:
            if n==2 or getattr(exc,'code',0) in (501,403,429,404): raise
            time.sleep(.7 * (2**n) + random.random())

def official(date):
    import sys
    sys.path.insert(0, str(ROOT/'vendor'))
    import xlrd
    url='https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/000300cons.xls'
    path=CACHE/'index.xls'
    if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime,CN).date()==now().date():
        book=xlrd.open_workbook(str(path))
    else:
        for trial in range(3):
            try:
                with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=15) as r:
                    data=r.read()
                book=xlrd.open_workbook(file_contents=data)
                CACHE.mkdir(exist_ok=True)
                path.write_bytes(data)
                break
            except Exception:
                if trial==2:
                    if not path.exists():raise
                    book=xlrd.open_workbook(str(path))
                time.sleep(1)
    sheet=book.sheet_by_index(0)
    stocks={}
    for i in range(1,sheet.nrows):
        d=sheet.cell_value(i,0)
        code=sheet.cell_value(i,4)
        key=('sh' if code.startswith('6') else 'sz')+code
        if re.fullmatch(PAT,key):stocks[key]=sheet.cell_value(i,5)
    stamp=datetime.strptime(d,'%Y%m%d').date()
    if len(stocks)!=300 or abs((datetime.fromisoformat(date).date()-stamp).days)>12:
        raise ValueError('中证指数样本表日期或数量异常，停止本次更新')
    return stocks,stamp.isoformat()

def universe(pool, custom, snapshot=None):
    if pool=='custom':
        items = {}
        for x in re.split(r'[,，;；\s]+', custom.lower().strip()):
            if not x:continue
            if x.isdigit():x=('sh' if x.startswith('6') else 'sz')+x
            if not re.fullmatch(PAT, x): raise ValueError('请输入有效的沪深 A 股六位代码')
            items[x]=''
        if not 1 <= len(items) <= 800: raise ValueError('自选池需要 1 至 800 个代码')
        return items
    cache=load(CACHE/(pool+'_universe.json'))
    if cache and cache['date']==now().date().isoformat():return cache['names']
    items={}
    node='hs_a'
    for n in range(1,81):
        url=('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
             f'Market_Center.getHQNodeData?page={n}&num=100&sort=symbol&asc=1&node={node}&symbol=&_s_r_a=page')
        rows=fetch(url) or []
        for r in rows:
            s=r['symbol']
            if not re.fullmatch(PAT,s):continue
            if pool=='main' and not s.startswith(('sh60','sz00')):continue
            items[s]=r['name']
            if snapshot is not None:snapshot[s]=r
        if len(rows)<100 or node=='hs300' and n==3:break
        time.sleep(.22)
    if pool=='hs300' and len(items)!=300 or pool!='hs300' and len(items)<2000:
        raise ValueError(f'股票池返回数量异常（{len(items)}），保留原快照')
    return items

def east(s,cutoff):
    sec=('1.' if s.startswith('sh') else '0.')+s[2:]
    url=('https://push2his.eastmoney.com/api/qt/stock/kline/get?secid='+sec+
         '&klt=101&fqt=0&lmt=640&end=20500101&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61')
    d=fetch(url)['data']
    if d['code']!=s[2:]:raise ValueError('行情代码不符')
    a=[]
    for rec in d['klines']:
        q=rec.split(',')
        if q[0]>cutoff:break
        o,c,h,l,v=map(float,q[1:6])
        if v<=0:continue
        if not 0<l<=min(o,c)<=max(o,c)<=h or (a and a[-1][0]>=q[0]):raise ValueError('价格或日期异常')
        row=[q[0],o,c,h,l,v*(100 if s.startswith('sh688') else 1)]
        # 东方财富的涨跌额相对除权参考价。小差额记现金，大差额用等价股数折算。
        if a and s!=INDEX and q[9]!='-':
            ref=round(c-float(q[9]),2)
            if ref>0 and abs(a[-1][2]-ref)>.008:
                row.append({'reference':ref,'previous':a[-1][2]})
        a.append(row)
    if not a:raise ValueError('没有日线')
    return {'name':d['name'],'bars':a,'src':'east'}

def sina(s,cutoff):
    data=fetch('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol='+s+'&scale=240&ma=no&datalen=640')
    seq=[]
    for x in data:
        if x['day']>cutoff:continue
        o,c,h,l,v=(float(x[k]) for k in ['open','close','high','low','volume'])
        if v<=0:continue
        if not 0<l<=min(o,c)<=max(o,c)<=h or (seq and seq[-1][0]>=x['day']):raise ValueError('日线异常')
        seq.append([x['day'],o,c,h,l,v if s.startswith('sh688') else v/100])
    if not seq:raise ValueError('没有日线')
    return {'name':s,'bars':seq,'src':'sina'}

unavailable={}
def bars(s,cutoff):
    last=None
    for provider in (east,tencent,sina):
        if time.time()<unavailable.get(provider,0):continue
        try:return provider(s,cutoff)
        except Exception as err:
            if provider!=sina: unavailable[provider]=time.time()+300
            last=err
    raise last or RuntimeError('行情源暂不可用')

def append_snapshot(cached,quote,day,s):
    if not quote or quote.get('ticktime','')<'15:00:00':return None
    try:
        o,c,h,l,v,ref=[float(quote[k]) for k in ('open','trade','high','low','volume','settlement')]
    except (KeyError,TypeError,ValueError):return None
    if not (0<l<=min(o,c)<=max(o,c)<=h and v>0 and ref>0):return None
    rows=cached['bars'];prev=rows[-1][2]
    if abs(prev-ref)>.009 and not quote['name'].startswith(('XD','XR','DR')):return None
    row=[day,o,c,h,l,v if s.startswith('sh688') else v/100]
    if abs(prev-ref)>.009:row.append({'reference':ref,'previous':prev})
    return {**cached,'bars':rows[-639:]+[row],'snapshot':day}

def tencent(s, cutoff):
    url='https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param='+s+',day,,,640,'
    info=fetch(url)['data'][s]
    seq=[]; prev=''
    for x in info['day']:
        d=x[0]
        if d>cutoff:continue
        if d<=prev: raise ValueError('日期重复或乱序')
        prev=d
        o,c,h,l,v=map(float,x[1:6])
        if not (0<l<=min(o,c)<=max(o,c)<=h and v>=0):raise ValueError('日线价格或成交量异常')
        if v==0:continue
        seq.append([d,o,c,h,l,v,*x[6:]])
    if not seq:raise ValueError('无完整日线')
    return {'name':info.get('qt',{}).get(s,[None,s])[1],'bars':seq}


def events(start,end,log=print):
    """用实施日分红汇总补日线中的缺项，过滤所有未来事件。"""
    from urllib.parse import urlencode
    path=CACHE/'actions.json'
    old=load(path,{'start':'','end':'','items':{}})
    if old['end']>=end and old['start']<=start:return old
    reuse=old['start'] and old['start']<=start
    since=max(start,(datetime.fromisoformat(old['end'])-timedelta(days=7)).date().isoformat()) if reuse else start
    records={}
    count=0
    for page in range(1,201):
        log(f'核对分红送转 · 第 {page} 页')
        params=dict(reportName='RPT_SHAREBONUS_DET',
            columns='SECURITY_CODE,EX_DIVIDEND_DATE,BONUS_IT_RATIO,PRETAX_BONUS_RMB,BONUS_RATIO,IT_RATIO',
            pageNumber=page,pageSize=500,sortColumns='EX_DIVIDEND_DATE,SECURITY_CODE',sortTypes='-1,1',
            source='WEB',client='WEB',filter=f"(EX_DIVIDEND_DATE>='{since}')(EX_DIVIDEND_DATE<='{end}')")
        res=fetch('https://datacenter-web.eastmoney.com/api/data/v1/get?'+urlencode(params))
        if not res.get('result'):raise ValueError(str(res)[:120])
        block=res['result']
        for q in block['data']:
            code=q['SECURITY_CODE']
            s=('sh' if code.startswith('6') else 'sz')+code
            d=q['EX_DIVIDEND_DATE'][:10]
            shares=q.get('BONUS_IT_RATIO') or ((q.get('BONUS_RATIO') or 0)+(q.get('IT_RATIO') or 0))
            records.setdefault(s,{})[d]=[(q['PRETAX_BONUS_RMB'] or 0)/10,shares/10]
            count+=1
        if page>=block['pages']:break
        time.sleep(.14)
    if count!=block['count'] or page!=block['pages']:raise ValueError('分红汇总分页不完整')
    if reuse:
        for s,v in old['items'].items():
            records.setdefault(s,{}).update({d:x for d,x in v.items() if d<since})
    state={'start':old['start'] if reuse else start,'end':end,'items':records}
    save(path,state)
    return state

def refresh(pool='main',custom='',log=print,force=False):
    clock=now()
    cutoff=(clock-timedelta(days=int(clock.hour*60+clock.minute<915))).date().isoformat()
    log('核对基准最近收盘日')
    old=load(CACHE/'hs300.json',{})
    index=old['index'] if not force and old.get('date')==cutoff and cutoff==clock.date().isoformat() else bars(INDEX,cutoff)
    date=index['bars'][-1][0]
    if (clock.date()-datetime.fromisoformat(date).date()).days>12:raise ValueError('基准数据过旧')
    try:events(index['bars'][0][0],date,log)
    except Exception as exc:log('分红源暂不可用，采用缓存和日线事件：'+str(exc))
    log('读取股票池')
    quotes={}
    names,asof=official(date) if pool=='hs300' else (universe(pool,custom,quotes),date)
    save(CACHE/(pool+'_universe.json'),{'date':asof,'names':names})
    folder=CACHE/'quotes'
    def one(s):
        path=folder/(s+'.json')
        cached=load(path)
        if not force and cached and cached['bars'][-1][0]==date:return cached
        time.sleep(.12+random.random()*.18)
        if re.search('ST|退',names[s].upper()):return {'name':names[s],'bars':[]}
        new=None
        if (not force and cached and date==clock.date().isoformat() and s in quotes
                and cached['bars'][-1][0]==index['bars'][-2][0]):
            new=append_snapshot(cached,quotes[s],date,s)
        if new is None:new=bars(s,date)
        save(path,new)
        return new
    ok={}; errors={};sources={}
    with futures.ThreadPoolExecutor(max_workers=6) as ex:
        tasks={ex.submit(one,s):s for s in names}
        for i,task in enumerate(futures.as_completed(tasks),1):
            s=tasks[task]
            try:
                data=task.result()
                nm=names[s] or data['name']
                if re.search('ST|退',nm.upper()):errors[s]='风险警示或退市标记';continue
                ok[s]=nm
                source=data.get('src','tencent')
                sources[source]=sources.get(source,0)+1
            except Exception as exc:errors[s]=str(exc)[:90]
            finally:
                if i%10==0 or i==len(names):log(f'更新日线 {i} / {len(names)}，已载入 {len(ok)}')
    failures=sum(v!='风险警示或退市标记' for v in errors.values())
    if not ok or failures>len(names)*.1:raise RuntimeError(f'{failures} 只下载失败或没有可用股票，未切换快照。请稍后重试。')
    meta={'pool':pool,'asof':asof,'date':date,'time':clock.strftime('%Y-%m-%d %H:%M'),'total':len(names),
          'names':dict(sorted(ok.items())),'errors':errors,'index':index,'sources':sources}
    save(CACHE/(pool+'.json'),meta)
    return meta

if __name__=='__main__':
    import sys
    refresh(sys.argv[1] if len(sys.argv)>1 else 'hs300',log=lambda s:print(s,flush=True))
