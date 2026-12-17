#!/usr/bin/env python3
"""Compare direction, decision and magnitude against the RTL-OPT DC archive."""
from collections import Counter
import csv
from decimal import Decimal as D
import hashlib
import json
import statistics
import sys

sys.dont_write_bytecode = True
from calibrate import ROOT, SUITE, STRATEGIES, STA_PROFILES, load, suite_cases, run
from summarize import dc_report, functional_result
from retry_maps import retry_config, retry_name

FIELDS = ('area', 'delay', 'power')
UNITS = ('面积 µm²', '最长路径 ps', '功耗 µW', '裕量 ps')
CONTROL = 'dc-netlist'
DC_LIKE, ORDERED = STA_PROFILES
LABEL = {DC_LIKE: 'DC 近似', ORDERED: '原波形'}


def csv_file(name, rows):
    with (ROOT/name).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def ppa(r):
    return {k: D(str(r[k])) for k in (*FIELDS, 'slack', 'cells')}


def changes(a, b, tol=0, slack=False):
    # Positive = worse. Slack improvements are increases, unlike path delay.
    signs = []
    for metric in FIELDS:
        if slack and metric == 'delay':
            step = a['slack'] - b['slack']
        else:
            step = b[metric] - a[metric]
        signs.append('=' if abs(step)*100 <= abs(a[metric])*tol else '↑' if step > 0 else '↓')
    return ''.join(signs)


def compare(dc, local):
    reverse = [a+b in ('↑↓', '↓↑') for a,b in zip(dc,local)]
    return ('一致' if dc==local else '反向' if any(reverse) else '持平差', reverse)


def accepts(signs):
    return signs[0]=='↓' and signs[1]!='↑'


def winner(signs):
    if signs=='===':
        return '相同'
    if '↑' not in signs:
        return '候选'
    if '↓' not in signs:
        return '普通'
    return '取舍'


def score(pairs, tol=0, slack=False):
    counts = Counter(n=len(pairs))
    error = {k:[] for k in FIELDS}
    for r in pairs:
        dc = changes(*r['dc'], tol, slack)
        local = changes(*r['local'], tol, slack)
        status, reverse = compare(dc,local)
        counts[status] += 1
        counts['反向项'] += sum(reverse)
        counts['同向项'] += sum(a==b for a,b in zip(dc,local))
        counts['占优相反'] += {winner(dc),winner(local)} == {'普通','候选'}
        counts['占优一致'] += winner(dc)==winner(local)
        counts[['都拒绝','误收','漏掉','都接受'][2*accepts(dc) + accepts(local)]] += 1
        for i,k in enumerate(FIELDS):
            counts[k+'_same'] += dc[i]==local[i]
            counts[k+'_reverse'] += reverse[i]
            for x,y in zip(r['local'],r['dc']):
                error[k].append(abs(x[k]/y[k]-1)*100)
    counts['决策相同'] = counts['都接受']+counts['都拒绝']
    for k in FIELDS:
        counts[k+'_med'] = round(statistics.median(error[k]),2)
    return counts


def validated_config(group):
    meta=load(ROOT/f'{group}-config.json')
    for name,digest in meta['sha256'].items():
        if hashlib.sha256((run.HERE/name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Rerun calibration after changing {name}')
    return json.dumps(meta,sort_keys=True).encode()


def read_run(group, method, case, name, config):
    path = ROOT/group/method/(name+'.json')
    item = load(path)
    retry = retry_name(item)
    if retry:
        method, config = retry, retry_config(config, retry)
        path = ROOT/group/retry/path.name
        item = load(path)
    if 'error' in item:
        raise RuntimeError(f"{path}: {item['error']}")
    rtl = (SUITE/case if group=='pairs' else ROOT/'llm-prep'/name) / (name+'.rtl.sv')
    key = hashlib.sha256(rtl.read_bytes()+config+method.encode()).hexdigest()
    if item['key'] != key or item['case']!=case or item['method']!=method:
        raise ValueError(f'stale result: {path}')
    if method != CONTROL and item['strict']:
        if item['sat'] not in ('proved','bounded-pass (8 steps)') or item['gate']!='match':
            raise ValueError(f'gate check inconclusive or failed: {path}')
    return item


def records(group):
    config = validated_config(group)
    cases = suite_cases()
    previous = {r['case']:r for r in load(SUITE/'results.json')}
    llm = group=='llm'
    if llm:
        if config != validated_config('pairs'):
            raise ValueError('Mismatched configurations')
        designs = [r for r in load(ROOT/'llm-prep/manifest.json') if r['eligible']]
    else:
        designs = [dict(case=c,name=c+'_ref',dc=dc_report(c+'_ref')) for c in cases]
    result = []
    for record in designs:
        case, name = record['case'], record['name']
        state, strict = functional_result(load(SUITE/case/'evaluation.json'),case)
        if strict != cases[case]:
            raise ValueError(f'Inconsistent cohort for {case}')
        reference, candidate = ppa(dc_report(case)), ppa(record['dc'])
        for method in [*STRATEGIES, *([] if llm else [CONTROL])]:
            runs = [read_run('pairs',method,case,case,config),
                    read_run(group,method,case,name,config)]
            for profile in STA_PROFILES:
                if profile==ORDERED and method==CONTROL:
                    measures = list(map(ppa,previous[case]['rows']['本地 OpenSTA · dc · ordered']))
                else:
                    measures = [ppa({**v, **v[profile]}) for v in runs]
                if profile==ORDERED and method=='default' and not llm:
                    expected = list(map(ppa,previous[case]['rows']['本地 OpenSTA · yosys · ordered']))
                    if measures != expected:
                        raise ValueError(f'{case}: default/ordered does not reproduce original')
                result.append(dict(case=case,name=name,method=method,profile=profile,
                                   strict=strict,state=state,comb=previous[case]['rtl_formal']=='proved',
                                   dc=[reference,candidate],local=measures,runs=runs))
    return result


def detail_rows(rows):
    for r in rows:
        dc, local = (changes(*r[k]) for k in ['dc','local'])
        status, rev = compare(dc,local)
        yield {'设计':r['case'],'候选':r['name'],'普通与专家功能':r['state'],
               '综合':r['method'],'分析':r['profile'],'DC 面积/延时/功耗':dc,
               '本地 面积/延时/功耗':local,'方向比较':status,
               '反向指标':'、'.join(k for k,v in zip(('面积','延时','功耗'),rev) if v),
               'DC 占优':winner(dc),'本地占优':winner(local),
               'DC 降面积且延时不增':'接受' if accepts(dc) else '拒绝',
               '本地降面积且延时不增':'接受' if accepts(local) else '拒绝',
               **{f'{label} {version} {col}': row[field]
                  for label,source in [('DC','dc'),('本地','local')]
                  for version,row in zip(['普通','候选'],r[source])
                  for field,col in zip([*FIELDS,'slack'],UNITS)}}


def measurement_rows(rows):
    seen=set()
    for r in rows:
        for i,name in enumerate((r['case'],r['name'])):
            key = (name,r['method'],r['profile'])
            if key in seen:
                continue
            seen.add(key)
            part = r['runs'][i]
            yield {'设计':r['case'],'版本':name,'综合':r['method'],'分析':r['profile'],
                   '执行策略含重试':part['method'],
                   '特殊快速映射':part['fast_exception'],'有序门级仿真':part.get('gate','见原套件'),
                   '门级SAT':part.get('sat','见原套件' if r['method']==CONTROL else '未重做'),
                   'DC 单元':r['dc'][i]['cells'],'本地单元':r['local'][i]['cells'],
                   **{f'{label} {col}': r[src][i][field]
                      for label,src in [('DC','dc'),('本地','local')]
                      for field,col in zip([*FIELDS,'slack'],UNITS)},
                   '网表sha256':part['netlist_sha256']}


def by(rows, method, profile):
    return [r for r in rows if r['method']==method and r['profile']==profile]


def subsets(group,rows):
    if group=='llm':
        return {'LLM':rows,'LLM 有变化':[r for r in rows if changes(*r['dc'])!='===']}
    return {'全量':rows,'去除 32 位除法器':[r for r in rows if r['case']!='divider_32bit'],
            '功能通过':[r for r in rows if r['strict']],
            '组合证明':[r for r in rows if r['strict'] and r['comb']]}


def ranking(rows,method,profile=DC_LIKE):
    pool = by(rows,method,profile)
    all_cases,verified = score(pool),score([r for r in pool if r['strict']])
    return (all_cases['反向'], verified['反向'], all_cases['反向项'],
            -all_cases['一致'], -all_cases['决策相同'])


def score_table(group, rows):
    for method in [*STRATEGIES,*([CONTROL] if group=='pairs' else [])]:
        for profile in STA_PROFILES:
            for label,pool in subsets(group,by(rows,method,profile)).items():
                for option,kwargs in [('原精度',{}),('±2% 视作持平',dict(tol=2)),
                                      ('裕量取代延时',dict(slack=True))]:
                    c=score(pool,**kwargs)
                    yield {'范围':label,'综合':method,'分析':profile,'判定':option,
                           **{k:c[k] for k in ('n','一致','持平差','反向','反向项','同向项',
                                              '决策相同','都接受','都拒绝','漏掉','误收','占优一致','占优相反')},
                           **{metric+title:c[k+'_'+suffix]
                              for metric,k in zip(['面积','延时','功耗'],FIELDS)
                              for title,suffix in [('一致','same'),('反向','reverse'),
                                                   ('数值中位绝对百分误差','med')]}}


def describe(pool):
    c = score(pool)
    return (f"{c['一致']} | {c['持平差']} | {c['反向']} | {c['反向项']} | "
            f"{c['area_reverse']} / {c['delay_reverse']} / {c['power_reverse']} | "
            f"{c['决策相同']} | {c['误收']} / {c['漏掉']}")


def markdown_table(pools):
    return [
        '| 综合与分析 | 全同 | 仅持平差 | 有反向 | 反向项数 | 反向项分布（面积 / 延时 / 功耗） | 决策一致 | 误收 / 漏掉 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|',
        *[f'| {title} | {describe(pool)} |' for title,pool in pools], '']


def winner_table(rows, configs):
    return markdown_table([(m+' · '+LABEL[p],by(rows,m,p)) for m,p in configs])


def sensitivity_table(rows,configs):
    lines = ['| 综合与分析 | 原精度有反向 | ±2% 有反向 | 用裕量有反向 | 占优判断相反 |',
             '|---|---:|---:|---:|---:|']
    for m,p in configs:
        pool=by(rows,m,p)
        st=score(pool)
        lines.append(f"| {m} · {LABEL[p]} | {st['反向']} | {score(pool,tol=2)['反向']} | "
                     f"{score(pool,slack=True)['反向']} | {st['占优相反']} |")
    return lines+['']


def agreement(rows, profile):
    """Only take a position when all six mappers make the same decision."""
    runs = [by(rows, m, profile) for m in STRATEGIES]
    votes = Counter()
    for group in zip(*runs, strict=True):
        if len({r['name'] for r in group}) != 1:
            raise ValueError('Inconsistent candidate order')
        truth = accepts(changes(*group[0]['dc']))
        decisions = {accepts(changes(*r['local'])) for r in group}
        if len(decisions) > 1:
            votes['review'] += 1
        elif truth in decisions:
            votes['accept' if truth else 'reject'] += 1
        else:
            votes['miss' if truth else 'false'] += 1
    return votes


def summary(pairs,llm):
    configs = sorted(((m,p) for m in STRATEGIES for p in STA_PROFILES),
                     key=lambda config: ranking(pairs,*config))
    chosen,profile_best = configs[0]
    title_best = chosen+' · '+LABEL[profile_best]
    full = by(pairs,chosen,profile_best)
    valid = [r for r in pairs if r['strict']]
    subset = [r for r in valid if r['comb']]
    dc = [changes(*r['dc']) for r in full]
    counts = score(full)
    old = by(pairs,'default',ORDERED)
    baseline = score(old)
    trimmed = [r for r in pairs if r['case']!='divider_32bit']
    secondary = sorted(configs,key=lambda cfg: ranking(trimmed,*cfg))[0]
    reduced = score(by(trimmed,*secondary))
    intro = (f"以降低反向判断为目标，**{title_best}** 排首位。"
             f"有 {counts['反向']} 对至少一项反向，{counts['一致']} 对三项全同，"
             f"{counts['持平差']} 对仅有持平差异。面积下降且延时不增加的决策与 DC 一致的有 "
             f"{counts['决策相同']}/{len(full)} 对。")
    if (chosen,profile_best) == ('default',ORDERED):
        intro += '原流程在这个目标下仍排第一。'
    else:
        intro += (f"原流程有 {baseline['反向']} 对反向，{baseline['一致']} 对全同，"
                  f"{baseline['决策相同']} 对决策一致。")
    text = [
        '# RTL-OPT 综合策略校准', '',
        f"普通版和专家版共 {len(full)*2} 份 RTL，构成 {len(full)} 对普通版 → 专家版。"
        f"参考为 RTL-OPT 的 DC 存档（compile，100 ps）。本地未运行 DC。", '',
        intro, '',
        '优先减少有反向的设计数。对六个策略与两种分析条件的组合，依次比较全量反向对数、功能通过集反向对数、'
        '全量反向项数、三项全同对数和决策一致数。若仍同分，沿用脚本中的方案声明顺序。'
        '归档网表对照和 LLM 结果均不参与选型。两种分析条件也在下表中分别列出，可在相同分析条件下比较综合策略。', '',
        '## 1. 全量方向对照', '',
        '任一指标一升一降即为有反向。三项方向不全同但差异均涉及一方持平，计入仅持平差。'
        '三列互斥。一个设计可以有多个反向项。全部方向按原始报告精度判定。'
        '决策示例要求面积严格下降且最长路径不增加，误收表示本地接受但 DC 拒绝，漏掉则相反。', '',
        *winner_table(pairs,configs),
        f"剔除有快速映射特例的 32 位除法器后，按相同规则排第一的是 {secondary[0]} · "
        f"{LABEL[secondary[1]]}，{reduced['n']} 对中 {reduced['反向']} 对出现反向。", '',
        f"DC 普通 → 专家三项下降数分别为 {sum(d[0]=='↓' for d in dc)}、"
        f"{sum(d[1]=='↓' for d in dc)}、{sum(d[2]=='↓' for d in dc)}。"
        '参考数据偏向专家版，不能把命中率解读成对未知设计的成功概率。', '',
        '## 2. 功能筛选后的方向对照', '',
        f"共 {len(by(valid,chosen,DC_LIKE))} 对通过原套件筛选，其中 {len(by(subset,chosen,DC_LIKE))} 对"
        "通过组合等价证明，时序电路只做 8 步有界验证。每种新映射都复查了这些设计的门级仿真与 SAT。"
        "其余设计只衡量与存档的数值趋势，不能据此采纳候选。", '',
        *winner_table(valid,configs),
        '## 3. 分离综合与分析条件', '',
        '使用相同的综合网表，比较原波形与 DC 近似条件。dc-netlist 行使用上游的 DC 存档网表，'
        '可以观察仅更换分析环境的影响。它不能用于新 RTL 的综合。', '',
        *markdown_table([(m+' · '+title,by(pairs,m,profile))
                         for m in dict.fromkeys(['default',chosen,CONTROL])
                         for profile,title in [(ORDERED,'原波形'),(DC_LIKE,'DC 近似')]]),
        '下表为各版本本地数值相对 DC 存档的绝对百分误差中位数。方向相同不代表数值接近。', '',
        '| 综合 | 分析 | 面积 | 最长路径 | 功耗 |',
        '|---|---|---:|---:|---:|']
    for m in [*STRATEGIES,CONTROL]:
        for profile in STA_PROFILES:
            stat = score(by(pairs,m,profile))
            text.append(f'| {m} | {profile} | ' + ' | '.join(f'{stat[k+"_med"]}%' for k in FIELDS) + ' |')
    secondary_method = 'timed' if chosen=='default' and profile_best==ORDERED else 'default'
    aside = by(pairs,secondary_method,ORDERED)
    text += ['', '将绝对变化不超过 2% 视为持平，或改看最差裕量（越大越好），检查排名是否依赖判定细节。'
             '占优判断相反要求一方认定普通版占优，另一方认定候选占优。占优要求三项不变差且至少一项改善。', '',
             *sensitivity_table(pairs,configs),
             '## 4. 普通 → 专家逐题判断', '',
             '三个箭头依次表示面积、最长路径和功耗，↓ 为降低，↑ 为增加，= 为持平。', '',
             f'| 设计 | 功能 | DC | {secondary_method} · 原波形 | {title_best} | 首选方案与 DC 对照 |',
             '|---|---|---|---|---|---|']
    for r,b in zip(full,aside,strict=True):
        assert r['name']==b['name']
        a,v,u = changes(*r['dc']),changes(*r['local']),changes(*b['local'])
        text.append(f"| {r['case']} | {r['state']} | {a} | {u} | {v} | {compare(a,v)[0]} |")
    text += ['', '[首选方案 40 对](selected.csv) · [80 份逐版本 PPA](pairs-ppa.csv) · [全部方向与决策](pairs-directions.csv)', '']
    if llm:
        held = by(llm,chosen,DC_LIKE)
        moved = [r for r in llm if changes(*r['dc'])!='===']
        text += ['## 5. 固定策略后的 LLM 复核', '',
                 f"从上游 160 份候选中选入 {len(held)} 份，覆盖 {len(set(r['case'] for r in held))} 个已有设计。"
                 "每个候选均与同一策略下的普通版比较。每份实现计一次，设计之间票数不等。"
                 "这是新实现的复核，题目与校准集重叠。", '',
                 *winner_table(llm,configs),
                 f"其中 {len(by(moved,chosen,DC_LIKE))} 份在 DC 下至少一项有变化，单独比较如下。", '',
                 *winner_table(moved,configs),
                 '[LLM 入选与排除](llm-screening.csv) · [LLM 逐版本 PPA](llm-ppa.csv) · [LLM 方向与决策](llm-directions.csv)', '']
    text += ['## 交叉检查能否减少误判', '',
             f'固定分析条件为{LABEL[profile_best]}。仅在六种综合策略对“面积下降且最长路径不增加”'
             '给出相同判断时自动决策。出现分歧则留待复查，复查项不算命中。此规则不参与排名。', '',
             '| 范围 | 总数 | 自动决策数 | 都接受 | 都拒绝 | 误收 | 漏掉 | 留待复查 |',
             '|---|---:|---:|---:|---:|---:|---:|---:|']
    for label, pool in [('功能通过',valid),('组合证明',subset),('LLM',llm)]:
        if pool:
            v = agreement(pool,profile_best)
            text.append(f"| {label} | {sum(v.values())} | {sum(v.values())-v['review']} | "
                        f"{v['accept']} | {v['reject']} | {v['false']} | {v['miss']} | {v['review']} |")
    retries = sorted({(r['method'],part['method'],part['name']) for r in pairs+llm
                      for part in r['runs'] if r['method'] != part['method']})
    if retries:
        text += ['', '## 运行例外', '',
                 '普通版 divider_32bit 对各策略沿用快速映射特例。以下重试保留了出错时的原始日志。'
                 'clean 表示在插入缓冲器前清理无扇出节点，extended 表示只延长执行时限。', '']
        for method in sorted({retry for _,retry,_ in retries}):
            text.append('- ' + method + ' 涉及 ' + '、'.join(
                f'`{name}`' for _,retry,name in retries if retry==method))
    text += ['', '[全量汇总及敏感性分析](scores.csv) · [方法与复现命令](../../experiments/rtl-opt-suite/CALIBRATION.md)', '']
    (ROOT/'README.md').write_text('\n'.join(text))
    return chosen,profile_best


def main():
    pairs = records('pairs')
    chosen = min(((m,p) for m in STRATEGIES for p in STA_PROFILES),key=lambda x: ranking(pairs,*x))
    csv_file('selected.csv',list(detail_rows(by(pairs,*chosen))))
    llm = [] if '--pairs-only' in sys.argv else records('llm')
    if llm:
        manifest=load(ROOT/'llm-prep/manifest.json')
        keys=('case','name','model','eligible','fm','dc_status','local_pair_pass',
              'simulation','sat','dc_simulation','simulation_error')
        csv_file('llm-screening.csv',[{k:r.get(k) for k in keys} for r in manifest])
    scores = []
    for group,rows in [('pairs',pairs),('llm',llm)]:
        if not rows:
            continue
        csv_file(group+'-directions.csv',list(detail_rows(rows)))
        csv_file(group+'-ppa.csv',list(measurement_rows(rows)))
        scores.extend(score_table(group,rows))
    csv_file('scores.csv',scores)
    if chosen!=summary(pairs,llm):
        raise RuntimeError('selection changed after holdout')
    print('Selected:', chosen)
    print(ROOT/'README.md')


if __name__=='__main__':
    main()
