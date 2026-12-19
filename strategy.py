"""三度日线研究策略。行是交易日，列是证券。价格单位元，交易量换算为股。"""
import os
os.environ['OPENBLAS_NUM_THREADS']='1'
os.environ['MKL_NUM_THREADS']='1'
import numpy as np
import pandas as pd
from market import CACHE,load,ROOT,now
from types import SimpleNamespace
import re
from math import floor

DEFAULT={'pool':'main','custom':'','cash':200000,'slots':5,'cap':20,'risk':1,'stop':6,
 'trail':10,'days':30,'score':70,'weight':30,'vol':1.35,'pull':.85,'commission':2.5,'tax':5,
 'slip':5,'transfer':.1,'regime':True,'mode':'AB','start':'','end':''}
RANGE={'cash':(10000,1e9),'slots':(1,30),'cap':(1,100),'risk':(.1,10),'stop':(1,30),
       'trail':(2,40),'days':(2,120),'score':(0,100),'weight':(0,80),'vol':(1,4),'pull':(.2,1.5),
       'commission':(0,30),'tax':(0,50),'slip':(0,100),'transfer':(0,5)}
FACTORS=['安全','量形态','异动','均线','形态','调整','进攻','相对强度']
FEATURES=['阳线占比','阳阴均量比','阳量聚集','当日量比','回调量比','均线离散','20日线斜率','20日相对收益',
          '5日涨幅','20日波动','离前高距离','星线','首次异动','收盘位置','日内涨幅','中期偏离']
def check(opts):
    p={**DEFAULT,**{k:v for k,v in opts.items() if k in DEFAULT}}
    if p['pool'] not in ['hs300','custom','all','main'] or p['mode'] not in ['AB','A','B']:raise ValueError('股票池或模式错误')
    for k,(a,b) in RANGE.items():
        v=float(p[k])
        if not a<=v<=b:raise ValueError(f'{k} 必须在 {a} 至 {b} 之间')
        p[k]=int(v) if k in ('days','slots') else v
    for k in ['start','end']:
        if p[k] and not re.fullmatch(r'\d{4}-\d{2}-\d{2}',p[k]):raise ValueError('日期格式不正确')
    if not isinstance(p['regime'],bool) or not isinstance(p['custom'],str):raise ValueError('参数类型错误')
    return p

def shift(x,d=1):
    y=np.roll(x,d,axis=0)
    y[:d if d>0 else 0]=np.nan if x.dtype.kind=='f' else 0
    if d<0:y[d:]=np.nan if x.dtype.kind=='f' else 0
    return y
def roll(x,n,fn='mean',least=None):
    return getattr(pd.DataFrame(x).rolling(n,min_periods=least or n),fn)().to_numpy().reshape(x.shape)
def change(x,d=1):return x/shift(x,d)-1

def action(row):
    bonus=div=0.
    for r in row[6:]:
        if not isinstance(r,dict):continue
        if 'reference' in r:
            prev=r['previous'];ref=r['reference']
            if 0 < prev-ref < prev*.1:div+=prev-ref
            else:bonus+=prev/ref-1
            continue
        text=r.get('FHcontent','')
        div+=float(r.get('fh_sh') or 0)/10
        bonus+=sum(float(v) for v in re.findall(r'(?:送|转增?|转)([\d.]+)股',text))/10
    return div,bonus

def panel(meta,codes):
    ix=meta['index']['bars']; dates=[r[0] for r in ix]; pos={d:i for i,d in enumerate(dates)}
    raw=np.full((7,len(ix),len(codes)),np.nan)
    book=load(CACHE/'actions.json',{}).get('items',{})
    for j,s in enumerate(codes):
        rows=load(CACHE/'quotes'/(s+'.json'))['bars']
        events=book.get(s,{})
        for r in rows:
            i=pos.get(r[0])
            if i is not None:
                amounts=events.get(r[0]) or action(r)
                raw[:,i,j]=[*r[1:6],*amounts]
    o,c,h,l,v,div,bonus=raw
    v*=np.array([1 if s.startswith('sh688') else 100 for s in codes])
    div=np.nan_to_num(div);bonus=np.nan_to_num(bonus)
    # 昨日持有一股在除权日的理论参考价。只从事件当日开始连乘，不回写历史。
    last=pd.DataFrame(c).ffill().to_numpy()
    prev=shift(last);ref=(prev-div)/(1+bonus)
    factor=np.cumprod(np.where((div+bonus>0)&(ref>0),prev/ref,1),axis=0)
    return SimpleNamespace(o=o,c=c,h=h,l=l,v=v,div=div,bonus=bonus,ref=ref,adj=factor,last=last)

def features(a,bench,p):
    O,C,H,L=[k*a.adj for k in (a.o,a.c,a.h,a.l)]
    V=a.v
    valid=np.isfinite(C)
    avg=roll(V,20,least=18); vol=V/shift(avg);r=change(C);r20=change(C,20)
    rel=r20-change(bench,20)[:,None]
    ma5,ma10,ma20,ma60=[roll(C,d,least=max(d-2,4)) for d in (5,10,20,60)]
    slope=change(ma20,5); ma5up=ma5>shift(ma5); gap=(np.maximum.reduce([ma5,ma10,ma20])-np.minimum.reduce([ma5,ma10,ma20]))/C
    # 先看截至昨日的底仓量，避免启动当日一根大阳量改变此前判断。
    def pre(x,n=20):return shift(roll(x,n,'sum',least=n-2))
    up=(C>O)&valid;dn=(C<O)&valid
    pu=pre(up)/np.maximum(pre(valid),1)
    vr=(pre(np.where(up,V,0))/np.maximum(pre(up),1))/(pre(np.where(dn,V,0))/np.maximum(pre(dn),1)+1)
    vr=np.clip(vr,.1,5)
    cluster=pre(up&shift(up))-pre(dn&shift(dn))
    strength= (pu>=.5).astype(int)+(vr>=1.2)+(cluster>0)
    flow=(strength>=2)
    fresh=(r>=.025)&(vol>=1.35)&up
    first=shift(roll(fresh,13,'max'),4)>0
    impulse=shift(roll(np.where(fresh,V,0),13,'max'),4)
    pull=shift(roll(V,3))/np.maximum(shift(avg,4),impulse)
    prevhigh=shift(roll(H,20,'max',18));pv3=shift(roll(H,3,'max'))
    h60=shift(roll(H,60,'max',55))
    loc=(C-L)/np.maximum(H-L,1e-6)
    star=shift(roll((abs(C-O)<=.25*(H-L))&(vol<.9)&(H>L),4,'max'))>0
    # 巨量下跳缺口延续15天，若重新收复缺口则取消限制。
    down_gap= (H<shift(L)*.985)&(vol>=1.6)
    pressure=shift(roll(np.where(down_gap,shift(L),0.),15,'max'))
    ceiling=(h60/C>1.01)&(h60/C<1.045)&(C<prevhigh)
    trend=(ma20>=ma60*.97)|(change(ma60,10)>=-.01)
    ready=(roll(valid,60,'sum')>=56)&valid&(V>0)&(shift(roll(V*a.c,20,least=18))>=3e7)&(a.c>=2)
    safe=ready&trend&(C>=pressure)&~ceiling&(r20<.32)&(C<ma20*1.16)&(slope>-.02)
    tight=shift(roll(gap,6,'min',4))<=.045
    maok=(C>ma5)&(ma5>=ma10*.995)&ma5up&(C>ma20)
    attack=up&(r>=.018)&(vol>=p['vol'])&(loc>=.63)
    A=tight&(C>prevhigh)&maok
    rest=(shift(roll(L,3,'min'))<prevhigh*.985)&(shift(roll(L,3,'min'))>=shift(ma20)*.955)
    B=first&(pull<=p['pull'])&rest&(slope>0)&(C>pv3)&maok
    riskC=(ma5<shift(ma5))&(C<ma10)&(C<shift(C))&(ma5<ma10)
    top=(vol>=1.8)&(r20>.12)&(loc<.48)&(((H-np.maximum(O,C))/C>=.025)|(r<-.035))
    weak=(C<ma20*.985)&(shift(C)<shift(ma20))
    exitcode=np.select([top,riskC,weak],[1,2,3],0).astype(np.uint8)
    factors=np.stack([safe*20,(pu>=.5)*6+(vr>=1.2)*8+(cluster>0)*6,first*10,
        maok*8+(slope>0)*4+(ma10>ma20)*3,(A|B)*10,(pull<=p['pull'])*6+star*4,
        attack*10,(rel>0)*5],-1).astype(np.uint8)
    score=factors.sum(-1).astype(np.uint8)
    typ=np.where(B,2,np.where(A,1,0)).astype(np.uint8)
    if p['mode']=='A':typ=A.astype(np.uint8)
    if p['mode']=='B':typ=2*B.astype(np.uint8)
    setup=safe&flow&attack&(typ>0)&(score>=p['score'])&(exitcode==0)
    x=np.stack([pu,vr,cluster,np.minimum(vol,6),np.minimum(pull,3),gap,slope,rel,
                change(C,5),roll(r,20,'std',18),C/prevhigh-1,star,first,loc,r,C/ma20-1],-1)
    return dict(X=x.astype('f'), score=score,parts=factors,typ=typ,setup=setup,
                exits=exitcode,ready=ready,safe=safe,flow=flow,attack=attack,adjopen=O,
                ma20=ma20/a.adj,change=r,vol=vol,pull=pull,pu=pu,vr=vr,cluster=cluster,star=star,rel=rel,
                support=shift(roll(L,5,'min'))/a.adj,liquidity=roll(V,20,least=18))

def learn(dates, X, op, idx_open, ready):
    """每月首个可用交易日重估岭回归。T+1到T+6开盘的相对收益均已在训练日前实现。"""
    T,N,K=X.shape
    out=np.full((T,N),np.nan);audit=[]
    target=shift(op,-6)/shift(op,-1)-(shift(idx_open,-6)/shift(idx_open,-1))[:,None]
    for i in range(150,T):
        if i!=150 and dates[i][:7]==dates[i-1][:7]:continue
        j=i+1
        while j<T and dates[j][:7]==dates[i][:7]:j+=1
        rows=slice(max(60,i-246),i-6)
        yy=target[rows];xx=X[rows];m=ready[rows]&np.isfinite(yy)&np.isfinite(xx).all(axis=2)
        if m.sum()<70:continue
        xx=xx[m].astype(float); yy=yy[m].clip(-.18,.18)
        mu=xx.mean(0);sig=np.maximum(xx.std(0),1e-6)
        z=((xx-mu)/sig).clip(-4,4)
        beta=np.linalg.solve(z.T@z+np.eye(K)*len(z)*.08,z.T@(yy-yy.mean()))
        cur=((X[i:j]-mu)/sig).clip(-4,4)
        out[i:j]=(cur@beta+yy.mean())
        audit.append(dict(date=dates[i],lastLabel=dates[i-1],n=int(len(z)),
                   factors=[dict(name=FEATURES[k],weight=round(beta[k]*10000,2)) for k in np.argsort(-abs(beta))[:6]]))
    # 排名仅在同日可用样本间计算，小池缩小排名的影响。
    out[~ready]=np.nan
    ranks=pd.DataFrame(out).rank(axis=1,method='average').to_numpy()
    num=np.isfinite(out).sum(1)[:,None]
    percent=50+100*(ranks-(num+1)/2)/np.maximum(num-1,12)
    return percent,out,audit

def build(meta,p,log=print):
    codes=list(meta['names'])
    idx=meta['index']['bars']
    dates=[x[0] for x in idx]
    bench=np.array([x[2] for x in idx]); op=np.array([x[1] for x in idx])
    arrays={}
    for start in range(0,len(codes),250):
        group=codes[start:start+250]
        log(f'计算三度因子 {start+len(group)} / {len(codes)}')
        a=panel(meta,group)
        fields=features(a,bench,p)
        for k,v in {**fields,**{k:vars(a)[k] for k in ('o','c','last','ref','div','bonus')}}.items():
            if k not in arrays: arrays[k]=np.empty((len(idx),len(codes),*v.shape[2:]),dtype=v.dtype)
            arrays[k][:,start:start+len(group)]=v
    b=SimpleNamespace(**arrays)
    log('逐月训练 AI 排序模型')
    b.ai,b.pred,b.audit=learn(dates,b.X,b.adjopen,op,b.ready)
    del b.X,b.adjopen
    w=p['weight']/100
    b.total=np.where(np.isfinite(b.ai),b.score*(1-w)+b.ai*w,b.score)
    b.market=~((bench<roll(bench,60)*.98)&(change(bench,20)<-.035))
    b.allow=b.setup&(b.market[:,None]|(not p['regime']))
    b.bench,b.dates,b.codes=bench,dates,codes
    b.limits=np.array([.2 if s.startswith(('sh688','sz30')) else .10 for s in codes])
    return b
