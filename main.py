"""本地研究工作台、命令行日报与静态快照。"""
import sys, threading, json, traceback, csv, io, os, argparse, webbrowser
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from market import ROOT,CACHE,now,refresh,load,save,INDEX,bars
from backtest import run,check,DEFAULT
from contextlib import contextmanager

REPORT=ROOT/'日报'
CONFIG=ROOT/'每日设置.json'
LATEST=ROOT/'最新结果.json'
PORT=18736
STATUS={'busy':False,'text':'就绪','error':''}
LOCK=threading.Lock()
def log(s):
    STATUS['text']=s
    print(s,flush=True)
@contextmanager
def process_lock():
    import msvcrt
    CACHE.mkdir(exist_ok=True)
    with open(CACHE/'run.lock','a+b') as f:
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise RuntimeError('已有任务运行，请稍后重试')
        try:yield
        finally:
            f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def chart(s,day):
    import re
    from market import PAT
    if not re.fullmatch(PAT,s):raise ValueError('代码错误')
    quote=load(CACHE/'quotes'/(s+'.json'),{'bars':[]})
    return [r[:6] for r in quote['bars'] if r[0]<=day][-95:]

def html(data=None):
    template=(ROOT/'界面.html').read_text(encoding='utf8')
    if data is None:return template
    keep=[q for q in data['rows'] if q['state'] in ['买入','候补','持有','卖出']]+data['rows'][:20]
    prices={q['code']:chart(q['code'],data['day']) for q in keep}
    payload=json.dumps({'data':data,'prices':prices},ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    return template.replace('/*SNAPSHOT*/null',payload,1)

def writefile(path,text,enc='utf-8'):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.part')
    tmp.write_text(text,encoding=enc)
    os.replace(tmp,path)

def summary(data):
    info=data['info'];p=data['params'];s=data['stats']
    names={'main':'沪深主板','all':'沪深 A 股','hs300':'沪深 300','custom':'自选'}
    day=data['day']; model=data.get('model')
    lines=[f"# {day} · 三度量化收盘筛选",f"{names[p['pool']]}，名单 {info['total']} 只，有当日收盘 {data['funnel'][0]} 只，符合技术及大盘条件 {data['funnel'][-1]} 只。",
           f"历史行情来自东方财富、腾讯和新浪，名单日期 {info['asof']}。公司行为汇总截至 {info.get('actionsThrough') or '暂无'}，合计 {info.get('actionCount',0)} 条。",
           f"AI 训练样本 {model['n']} 条，最后标签日 {model['lastLabel']}，排序权重 {p['weight']:g}%。" if model else 'AI 样本不足，退回规则排序。',
           '以下是模拟组合的下一交易日计划。若卖出受阻或开盘触及限制，订单可能无法执行。']
    lines.append(f"模拟持仓 {len(data['holdings'])} / {p['slots']}，可用资金 {data['cash']:,.2f} 元。每日按当前样本重放历史，持仓为回测末端状态，不对应实际账户。")
    if len(data['holdings'])==p['slots'] and all(v['action']=='持有' for v in data['holdings']):
        lines.append('持仓已满且没有退出信号。符合筛选的未持有标的仅作为候补。')
    for state in ('买入','卖出','候补'):
        group=[q for q in data['rows'] if q['state']==state]
        lines+=['',f'## {state}（{len(group)}）']
        if not group:lines.append('无')
        for q in group[:20]:
            lines.append(f"- {q['name']} {q['code']} · {q['reason']} · 收盘 {q['price']} · 量比 {q['vol']} · 三度 {q['score']} · AI分位 {q['ai']} · 综合 {q['rank']} · 20日线 {q['ma']}")
    lines.append('## 模拟持仓')
    for q in data['holdings']:
        lines.append(f"- {q['code']} {q['name']} · {q['qty']} 股 · 收盘风控线 {q['stop']} · {q['action']}")
        if q['frozen']:lines.append(f"- {q['name']} {q['code']} 停牌或缺报，待处理状态 {q['action']}")
    lines+=['','## 验证边界',f"固定当前样本回测 {data['curve'][0]['date']} 至 {day}，策略 {s['ret']:.2f}%，沪深300 {s['base']:.2f}%，最大回撤 {s['dd']:.2f}%。",
         f"同区间纯规则收益 {data['rulesOnly']['ret']:.2f}%。存在幸存者偏差，除权、税费及撮合均为近似。AI 分位不是上涨概率。仅供研究，不下单。"]
    return '\n\n'.join(lines)

def write_report(data):
    day=data['day']
    folder=REPORT/day
    folder.mkdir(exist_ok=True,parents=True)
    writefile(folder/'收盘简报.md',summary(data))
    for fname,rows,cols in [
        ('选股明细',data['rows'],{'code':'代码','name':'名称','state':'模拟计划','zone':'区域','reason':'原因','price':'收盘','chg':'涨跌%','score':'规则分','ai':'AI分位','rank':'综合分','vol':'量比','ma':'MA20','support':'前5日低点','issues':'限制项'}),
        ('交易流水',data['logs'],{'date':'处理日','signal':'信号日','code':'代码','name':'名称','action':'动作','price':'模拟成交价','qty':'股数','fee':'费用','why':'原因','ret':'收益率%','pnl':'盈亏'}),
        ('每日净值',data['curve'],dict(date='日期',nav='权益',ret='收益%',base='基准%',dd='回撤%',exposure='仓位%'))]:
        buf=io.StringIO(newline='');w=csv.writer(buf);w.writerow(cols.values())
        for q in rows:
            vs=[q[k] if k!='issues' else ' / '.join(q[k]) for k in cols]
            w.writerow([("'"+v if isinstance(v,str) and v[:1] in ('=','+','-','@') else v) for v in vs])
        writefile(folder/(fname+'.csv'),buf.getvalue(),'utf-8-sig')
    save(folder/'运行参数.json',{'params':data['params'],'info':data['info'],'model':data['model']})
    writefile(ROOT/'每日选股.html',html(data))
    save(CACHE/'daily.json',data)
    return summary(data)

def execute(opts,mode):
    p=check(opts)
    with process_lock():
        if mode=='save':
            save(CONFIG,{**p,'end':''})
            return '已保存每日设置，结束日期自动随最新收盘日滚动。'
        if mode=='daily':
            day=now().date().isoformat()
            if now().weekday()>4:return '周末跳过'
            if (now().hour,now().minute)<(15,15):return '等待北京时间 15:15 之后再执行'
            p['end']=''
            bar=bars(INDEX,day)['bars'][-1]
            if bar[0]!=day:return f'未发布 {day} 基准收盘数据，休市或数据延迟，已跳过。最近交易日 {bar[0]}。'
        if mode in ('update','daily'):meta=refresh(p['pool'],p['custom'],log)
        else:
            meta=load(CACHE/(p['pool']+'.json'))
            if not meta:raise ValueError('所选股票池还没有本地行情，请先点“更新并筛选”')
            if p['pool']=='custom':
                from market import universe
                if set(universe('custom',p['custom']))!=set(meta['names'])|set(meta['errors']):
                    raise ValueError('自选列表已变化，请先点“更新并筛选”')
        if p['pool']=='hs300' and not meta.get('asof'):raise ValueError('请先更新官方样本表')
        if mode=='daily' and meta['date']!=day:raise ValueError('非当日数据，未生成日报')
        data=run(meta,p,log)
        if data['day']==meta['date'] and data['funnel'][0]<len(meta['names'])*.92:
            raise ValueError('收盘覆盖率不足 92%，未发布结果。请检查网络和停牌情况。')
        if mode in ('daily','publish'):
            if data['day']!=meta['date']:raise ValueError('历史日期不能写入最新日报')
            print(write_report(data))
        save(LATEST,data)
        return '完成 · '+data['day']

def job(opts,mode):
    try:STATUS['text']=execute(opts,mode)
    except Exception as e:
        STATUS['error']=str(e) or type(e).__name__;STATUS['text']='未完成，保留上次结果';traceback.print_exc()
    finally:STATUS['busy']=False

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,v,code=200,page=False):
        body=(v if page else json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(',',':'))).encode()
        self.send_response(code);self.send_header('Content-Type',('text/html' if page else 'application/json')+'; charset=utf-8')
        self.send_header('Cache-Control','no-store');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Length',str(len(body)));self.end_headers()
        try:self.wfile.write(body)
        except (ConnectionAbortedError,ConnectionResetError,BrokenPipeError):pass
    def local(self):return self.headers.get('Host') in [f'127.0.0.1:{PORT}',f'localhost:{PORT}']
    def do_GET(self):
        if not self.local():return self.reply({},403)
        path=urlsplit(self.path);q=parse_qs(path.query)
        try:
            if path.path=='/':return self.reply(html(),page=True)
            if path.path=='/state':return self.reply({**STATUS,'clock':now().date().isoformat(),'daily':load(CONFIG,DEFAULT)})
            if path.path=='/result':return self.reply(load(CACHE/'daily.json' if 'daily' in q else LATEST))
            if path.path=='/chart':return self.reply(chart(q['code'][0],q['day'][0]))
            self.reply({},404)
        except Exception as err:self.reply({'error':str(err)},400)
    def do_POST(self):
        if not self.local() or self.headers.get('Origin')!='http://'+self.headers['Host'] or self.headers.get_content_type()!='application/json':
            return self.reply({},403)
        if self.path!='/run':return self.reply({},404)
        try:
            n=int(self.headers['Content-Length'])
            if not 0<n<25000:raise ValueError('请求过长')
            payload=json.loads(self.rfile.read(n));mode=payload['mode']
            if mode not in ('update','test','save','daily'):raise ValueError('未知操作')
            with LOCK:
                if STATUS['busy']:raise ValueError('请等待当前操作结束')
                opts=check(payload['params'])
                STATUS.update(busy=True,error='',text='正在启动')
                threading.Thread(target=job,args=(opts,mode),daemon=True).start()
            self.reply({'ok':True})
        except Exception as err:self.reply({'error':str(err)},400)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--run',choices=['daily','publish','update','test'])
    parser.add_argument('--no-browser',action='store_true')
    args=parser.parse_args()
    if not CONFIG.exists():save(CONFIG,DEFAULT)
    if args.run:
        try:log(execute(load(CONFIG),args.run))
        except Exception as exc:
            writefile(ROOT/'最近运行错误.txt',now().isoformat()+' '+str(exc))
            raise
    else:
        url=f'http://127.0.0.1:{PORT}/'
        try:server=ThreadingHTTPServer(('127.0.0.1',PORT),Handler)
        except OSError as e:
            if getattr(e,'winerror',0)==10048 and not args.no_browser:
                webbrowser.open(url);sys.exit(0)
            raise
        print('三度量化 '+url+'   关闭此窗口即可停止服务。',flush=True)
        if not args.no_browser:threading.Timer(.5,lambda:webbrowser.open(url)).start()
        server.serve_forever()
