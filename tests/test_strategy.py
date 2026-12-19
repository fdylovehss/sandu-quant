import unittest
from types import SimpleNamespace
import numpy as np
import pandas as pd
from market import load, CACHE, ROOT, append_snapshot, universe
from strategy import DEFAULT, build, check, learn, action
from backtest import simulate, commission

class EngineTests(unittest.TestCase):
    def fixture(self):
        n=158
        dates=pd.bdate_range('2023-05-01',periods=n).strftime('%Y-%m-%d').tolist()
        x=np.ones((n,1))
        b=SimpleNamespace(o=x*10,c=x*10,last=x*10,limits=np.array([.1]),bench=np.ones(n)*3000,
            div=0*x,bonus=0*x,ref=x*10,codes=['sh600000'],dates=dates,
            exits=x.astype(int)*0,allow=x.astype(bool)&False,total=x*80,typ=x,liquidity=x*1e7)
        b.allow[150,0]=True
        return b
    def sim(self,b,**args):
        return simulate(b,{'names':{'sh600000':'样本'}},check(args))
    def test_orders_delayed_one_session_and_closure(self):
        b=self.fixture()
        b.exits[151]=2
        a=self.sim(b)
        self.assertEqual([v['date'] for v in a['logs']],b.dates[151:153])
        self.assertEqual(a['logs'][0]['qty']%100,0)
        self.assertLess(a['stats']['ret'],0)
        self.assertAlmostEqual(a['cash'],DEFAULT['cash']+a['logs'][-1]['pnl'],places=2)
        self.assertEqual(a['stats']['closed'],1)
    def test_cancel_at_limit_or_gap(self):
        for op in [11.,10.55,np.nan]:
            b=self.fixture();b.o[151]=op
            a=self.sim(b);self.assertEqual(a['logs'][0]['action'],'撤买')
            self.assertEqual(a['stats']['ret'],0)
    def test_sell_blocked_then_retried(self):
        b=self.fixture()
        b.exits[151]=2;b.o[152]=9;b.o[153]=np.nan
        a=self.sim(b);self.assertEqual([v['action'] for v in a['logs']],['买入','延卖','延卖','卖出'])
        self.assertEqual(a['logs'][-1]['signal'],b.dates[151])
    def test_dividend_and_bonus(self):
        b=self.fixture();b.div[152]=.4;b.bonus[152]=.2
        b.o[152:]=8;b.c[152:]=8;b.last[152:]=8
        a=self.sim(b)
        self.assertEqual(a['curve'][1]['nav'],a['curve'][2]['nav'])
        self.assertEqual(a['holdings'][0]['qty'],int(1.2*a['logs'][0]['qty']))
        self.assertEqual(action([0]*6+[dict(FHcontent='10派2元转3股',fh_sh='2')]),(.2,.3))
    def test_charge(self):
        self.assertAlmostEqual(commission(10000,DEFAULT,True),10.1)
        self.assertAlmostEqual(commission(10000,DEFAULT,False),5.1)
    def test_no_same_day_final_fills(self):
        b=self.fixture();a=self.sim(b,end=b.dates[150])
        self.assertFalse(a['logs']);self.assertEqual(a['signals'][0]['side'],'买入')
    def test_model_future_invariance(self):
        rng=np.random.default_rng(431)
        T,N=270,9
        days=pd.bdate_range('2023-01-01',periods=T).strftime('%Y-%m-%d').tolist()
        X=rng.normal(size=(T,N,16));op=rng.uniform(5,10,size=(T,N));idx=np.ones(T)*100
        avail=op>0
        q,p,a=learn(days,X,op,idx,avail)
        self.assertTrue(all(r['lastLabel']<r['date'] for r in a))
        self.assertTrue(np.isfinite(p[210]).all())
        op[211:]*=1.3;X[211:]+=20;idx[211:]+=45
        q2,p2,_=learn(days,X,op,idx,avail)
        np.testing.assert_allclose(q[:211],q2[:211],equal_nan=True)
        np.testing.assert_allclose(p[:211],p2[:211],equal_nan=True)
    def test_cutoff_real_quotes(self):
        meta=load(CACHE/'main.json')
        if not meta:self.skipTest('没有缓存')
        meta['names']=dict(list(meta['names'].items())[:14])
        a=build(meta,DEFAULT,lambda s:None)
        stop=len(a.dates)-71
        meta['index']['bars']=meta['index']['bars'][:stop]
        b=build(meta,DEFAULT,lambda s:None)
        for k in ['allow','exits','typ','score','total','pred']:
            np.testing.assert_allclose(vars(a)[k][:stop],vars(b)[k],atol=1e-6,equal_nan=True)
        self.assertEqual(simulate(a,meta,check({'end':b.dates[-1]}))['logs'],simulate(b,meta,DEFAULT)['logs'])
    def test_snapshot(self):
        q=dict(ticktime='15:00:00',trade=9.8,open=10,high=10,low=9.7,volume=10000,settlement=10,name='测试')
        a={'bars':[['2026-11-26',10,10,10,10,50]]}
        x=append_snapshot(a,q,'2026-11-27','sh600000')
        self.assertEqual(x['bars'][-1][-1],100)
        q['ticktime']='14:59:00'
        self.assertIsNone(append_snapshot(a,q,'2026-11-27','sh600000'))
    def test_input(self):
        self.assertEqual(set(universe('custom','600000，000001 302132')),{'sh600000','sz000001','sz302132'})
        with self.assertRaises(ValueError):universe('custom','abc')
        with self.assertRaises(ValueError):check({'stop':0})
    def test_publish_consistency(self):
        d=load(CACHE/'daily.json')
        if not d:self.skipTest('没有日报')
        self.assertEqual(d['stats']['n'],len([q for q in d['logs'] if q['qty']]))
        self.assertTrue(all(q['date']>q['signal'] for q in d['logs']))
        self.assertTrue(all(q['score']==sum(q['parts']) for q in d['rows']))
        self.assertTrue(all(q['count']<=d['params']['slots'] for q in d['curve']))
        self.assertEqual(sum(q['eligible'] for q in d['rows']),d['funnel'][-1])
        if d['params']['pool']=='main':
            self.assertTrue(all(q['code'].startswith(('sh60','sz00')) for q in d['rows']))

if __name__=='__main__':
    unittest.main()
