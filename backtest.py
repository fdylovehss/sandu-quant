"""收盘决策、次日开盘撮合。持仓、未成交订单、每日净值及因子证据统一记录。"""
from strategy import *
from market import save
from math import isfinite

EXIT=['','高位放量转弱','C区均线下扣','连续失守20日线']
def rnd(v,n=2):return round(float(v),n) if isfinite(v) else None
def commission(money,p,sell):
    return max(5,money*p['commission']/10000)+money*(p['transfer']+(p['tax'] if sell else 0))/10000

def reason(b,i,j,pos,p):
    if not np.isfinite(b.c[i,j]):return ''
    net=pos['qty']*b.c[i,j]+pos['div']
    pos['peak']=max(pos['peak'],net)
    if net<=pos['cost']*(1-p['stop']/100):return '固定止损'
    if net<=pos['peak']*(1-p['trail']/100):return '回撤止盈止损'
    if b.exits[i,j]:return EXIT[b.exits[i,j]]
    if i-pos['i']+1>=p['days']:return '持有到期'
    return ''

def simulate(b,meta,p):
    dates=b.dates; codes=b.codes
    begin=max(150,int(np.searchsorted(dates,p['start'] or dates[150])))
    end=int(np.searchsorted(dates,p['end'] or dates[-1],side='right'))-1
    if end<begin:raise ValueError(f'区间内无可回测交易日，可用 {dates[150]} 至 {dates[-1]}')
    cash=nav=p['cash']; slip=p['slip']/1e4
    pos={}; sells={}; buys=[]; logs=[]; curve=[]; closed=[]; trades=[];signals=[];fees=0.; peak=nav
    def event(i,j,action,why,origin,price=0,qty=0,cost=0,ret=None,pnl=None):
        s=codes[j]
        e=dict(date=dates[i],signal=dates[origin],code=s,name=meta['names'][s],action=action,
               price=rnd(price,3),qty=qty,fee=rnd(cost),why=why,ret=ret,pnl=pnl)
        logs.append(e)
        if qty:trades.append(e)
    for i in range(begin,end+1):
        # 先记除权除息，再处理上一收盘时已知的订单。
        for j,v in pos.items():
            payout=v['qty']*b.div[i,j];cash+=payout;v['div']+=payout
            v['qty']=int(round(v['qty']*(1+b.bonus[i,j])))
        for j,(why,t) in list(sells.items()):
            price=b.o[i,j];floor_px=round(b.ref[i,j]*(1-b.limits[j])+1e-8,2)
            if not isfinite(price) or price<=floor_px+.0001:
                event(i,j,'延卖','停牌/缺报' if not isfinite(price) else '开盘跌停',t)
                continue
            v=pos.pop(j);del sells[j]
            assert v['i']<i
            price=max(price*(1-slip),floor_px);gross=price*v['qty']
            fee=commission(gross,p,True);fees+=fee;cash+=gross-fee
            pnl=gross-fee+v['div']-v['cost'];ret=pnl/v['cost']
            closed.append(ret)
            event(i,j,'卖出',why,t,price,v['qty'],fee,rnd(ret*100),rnd(pnl))
        for j in buys:
            price=b.o[i,j];ref=b.ref[i,j]
            high=round(ref*(1+b.limits[j])+1e-8,2)
            if not isfinite(price):why='停牌/缺报'
            elif price>=high-.0001:why='开盘涨停'
            elif abs(price/ref-1)>.05:why='开盘跳空超过5%'
            elif len(pos)>=p['slots']:why='无可用仓位'
            else:why=''
            if why:
                event(i,j,'撤买',why,i-1);continue
            price=min(price*(1+slip),high)
            budget=min(cash,nav*p['cap']/100,nav*p['risk']/p['stop'])
            unit=200 if codes[j].startswith('sh688') else 100
            qty=int(min(budget/price,b.liquidity[i-1,j]*.01)//unit)*unit
            while qty>0 and qty*price+commission(qty*price,p,False)>budget:qty-=unit
            if qty<=0:
                event(i,j,'撤买','资金或流动性不足一手',i-1);continue
            fee=commission(qty*price,p,False);fees+=fee;cost=qty*price+fee;cash-=cost
            pos[j]=dict(i=i,cost=cost,qty=qty,peak=cost,div=0.,price=price)
            event(i,j,'买入',('B区再启动' if b.typ[i-1,j]==2 else 'A区突破'),i-1,price,qty,fee)
        assert cash>=-.001 and len(pos)<=p['slots']
        nav=cash+sum(b.last[i,j]*v['qty'] for j,v in pos.items())
        peak=max(peak,nav)
        curve.append(dict(date=dates[i],nav=rnd(nav),ret=rnd((nav/p['cash']-1)*100,4),
                    base=rnd((b.bench[i]/b.bench[begin]-1)*100,4),dd=rnd((nav/peak-1)*100,4),
                    exposure=rnd(100*(1-cash/nav)),count=len(pos)))
        for j,v in pos.items():
            if j in sells:continue
            why=reason(b,i,j,v,p)
            if why:
                sells[j]=(why,i)
                signals.append(dict(date=dates[i],code=codes[j],name=meta['names'][codes[j]],side='卖出',reason=why,rank=None))
        ranked=sorted([int(j) for j in np.flatnonzero(b.allow[i]) if j not in pos],key=lambda j:-b.total[i,j])
        buys=ranked[:max(0,p['slots']-len(pos)+len(sells))]
        for j in ranked:
            signals.append(dict(date=dates[i],code=codes[j],name=meta['names'][codes[j]],
                          side='买入' if j in buys else '候补',reason='B区再启动' if b.typ[i,j]==2 else 'A区突破',rank=rnd(b.total[i,j],1)))
    stats=metrics(curve,closed,fees,len(trades))
    holdings=[]
    for j,v in pos.items():
        code=codes[j]
        holdings.append(dict(code=code,name=meta['names'][code],qty=v['qty'],price=rnd(v['price'],3),date=dates[v['i']],
            last=rnd(b.last[end,j]),frozen=not isfinite(b.c[end,j]),days=end-v['i']+1,
            ret=rnd(((b.last[end,j]*v['qty']+v['div'])/v['cost']-1)*100),
            stop=rnd((max(v['cost']*(1-p['stop']/100),v['peak']*(1-p['trail']/100))-v['div'])/v['qty']),
            action=sells[j][0] if j in sells else '持有'))
    return dict(curve=curve,logs=logs,signals=signals,stats=stats,holdings=holdings,cash=rnd(cash))

def metrics(curve,closed,fees,n):
    v=np.array([a['nav'] for a in curve]);r=v[1:]/v[:-1]-1
    return dict(ret=curve[-1]['ret'],base=curve[-1]['base'],dd=min(a['dd'] for a in curve),
       annual=rnd(((v[-1]/v[0])**(242/len(r))-1)*100) if len(r)>=30 else None,
       sharpe=rnd(r.mean()/r.std(ddof=1)*np.sqrt(242)) if len(r)>1 and r.std()>1e-10 else None,
       win=rnd(np.mean(np.array(closed)>0)*100) if len(closed) else None,
       n=n,closed=len(closed),fees=rnd(fees),exposure=rnd(np.mean([a['exposure'] for a in curve])))

def snapshot(b,meta,p,result):
    i=b.dates.index(result['curve'][-1]['date']);rows=[]
    act={q['code']:q['side'] for q in result['signals'] if q['date']==b.dates[i]}
    held={q['code']:q['action'] for q in result['holdings']}
    for j,s in enumerate(b.codes):
        if not isfinite(b.c[i,j]):continue
        if s in held:state='持有' if held[s]=='持有' else '卖出'
        elif s in act:state=act[s]
        elif b.setup[i,j]:state='风控暂停'
        elif b.exits[i,j]:state='转弱'
        else:state='观察'
        issues=[]
        if not b.ready[i,j]:issues.append('历史或流动性不足')
        elif not b.safe[i,j]:issues.append('趋势、压力或涨幅未通过')
        if not b.flow[i,j]:issues.append('量形态不足两项')
        if not b.typ[i,j]:issues.append('未形成所选 A/B 结构')
        if not b.attack[i,j]:issues.append('量价进攻未确认')
        if b.score[i,j]<p['score']:issues.append('规则分不足')
        if not b.market[i] and p['regime']:issues.append('大盘过滤')
        if b.exits[i,j]:issues.append(EXIT[b.exits[i,j]])
        rows.append(dict(code=s,name=meta['names'][s],state=state,zone=['—','A','B'][b.typ[i,j]],
            price=rnd(b.c[i,j]),chg=rnd(100*b.change[i,j]),score=int(b.score[i,j]),rank=rnd(b.total[i,j],1),
            ai=rnd(b.ai[i,j],1),pred=rnd(100*b.pred[i,j],3),vol=rnd(b.vol[i,j]),pull=rnd(b.pull[i,j]),
            pu=rnd(b.pu[i,j]*100,1),vr=rnd(b.vr[i,j]),cluster=rnd(b.cluster[i,j],0),rel=rnd(b.rel[i,j]*100),
            star=bool(b.star[i,j]),ma=rnd(b.ma20[i,j]),support=rnd(b.support[i,j]),
            parts=b.parts[i,j].tolist(),issues=issues,eligible=bool(b.allow[i,j]),
            reason=held.get(s) or EXIT[b.exits[i,j]] or ('突破20日高点' if b.typ[i,j]==1 else '回调后突破3日高点' if b.typ[i,j]==2 else '等待形态')))
    rows.sort(key=lambda q:(not q['eligible'],-q['rank']))
    ready=b.ready[i];safe=b.safe[i]; flow=safe&b.flow[i]
    funnel=[int(x.sum()) for x in [np.isfinite(b.c[i]),ready,safe,flow,flow&(b.typ[i]>0),b.setup[i],b.allow[i]]]
    audit=[z for z in b.audit if z['date']<=b.dates[i]]
    if not audit or audit[-1]['date'][:7]!=b.dates[i][:7]: audit=[]
    return dict(rows=rows,day=b.dates[i],market=bool(b.market[i]),model=audit[-1] if audit else None,
                funnel=funnel,trainings=len(audit),minDay=b.dates[150])

def run(meta,opts,log=print):
    p=check(opts);b=build(meta,p,log)
    actions=load(CACHE/'actions.json',{})
    meta={**meta,'actionsThrough':actions.get('end'),'actionCount':sum(len(actions.get('items',{}).get(s,{})) for s in b.codes)}
    log('模拟成交、核对净值')
    result=simulate(b,meta,p)
    result.update(snapshot(b,meta,p,result))
    result.update(params=p,info={k:v for k,v in meta.items() if k not in ['names','index']},
                  created=now().strftime('%Y-%m-%d %H:%M'),factors=FACTORS)
    if p['weight']:
        result['rulesOnly']=simulate(SimpleNamespace(**{**vars(b),'total':b.score.astype(float)}),meta,p)['stats']
    else:result['rulesOnly']=result['stats']
    return result
