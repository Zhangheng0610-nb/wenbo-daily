"""Concrete institution actions used consistently for recall and ranking.

No publisher/domain/editorial-note bonuses: the subject and action must occur
in article title, summary or body. These are leads, never publication approval.
"""
import re

SUBJECT = r'(?:博物馆|博物院|美术馆|纪念馆|史密森尼|卢浮宫|\b(?:museums?|galleries|gallery|smithsonian|louvre|guggenheim|rijksmuseum)\b)'


# News-action pairs: an identifiable heritage object plus a completed action.
# Match each report separately, not an unrelated keyword in publisher metadata
# or a different article clustered beside it. These are discovery leads only.
RETURN_OBJECT = r'文物|古文献|古籍|帛书|简牍|敦煌写本|古代手稿|古代典籍|国宝|流失藏品|流失文献|馆藏文献'
RETURN_ACTION = r'回归祖国|回归中国|回归故土|(?:全部|完整|正式|成功|已)回归|归国|归来|返还|归还|移交|交接|追索成功|追索返还|回流'
RETURN_NONACTION = r'呼吁|有望|将于|拟|期待|为何|如何|建议|应当|可能|返还之路|返还机制|返还问题|返还研究|返还政策|返还争议|返还诉讼|成果展|主题展|展览|展出|展讯|开展|亮相|故事|工作纪实|文化随笔|文物的流失与归来|谈海外回归'
# Ordinary loan renewals/returns are not restitution. Apply to headline
# only; a restitution article may discuss past loans in its body.
ROUTINE_LOAN_RETURN = r'(?:借展|借阅|借用).{0,20}(?:如期归还|到期归还|期满归还|归还原馆|返还原馆|归还借出方)|(?:借展|借阅|借用)(?:到期|期满).{0,16}(?:归还|返还)|归还借展文物'
RESTITUTION_CONTEXT = r'流失|追索|非法|盗掘|掠夺|战时'
CONSERVATION_OBJECT = r'文物|馆藏|国宝重器|青铜器|青铜重器|古籍|古代壁画|出土器物|古代器物|帛书|简牍|古代雕塑|古代彩塑|古代纺织品'
CONSERVATION_METHOD = r'(?<![a-z])ct(?![a-z])|计算机断层|无损检测|无损成像|三维复原|三维重建|数字复原|数字修复|数字化复原|科技保护|科技修复|保护修复'
CONSERVATION_RESULT = r'(?:研究|保护|修复|复原|检测|分析|数字化|科技)成果.{0,8}(?:正式发布|发布|公布|揭晓)|(?:正式发布|公布|揭晓).{0,10}(?:研究|保护|修复|复原|检测|数字化)成果|首次(?:揭示|确认|还原|复原|实现|完成)|(?:修复|复原|保护|重建).{0,8}(?:完成|验收)'
NON_NEWS = r'论文|综述|探析|考释|辨析|学术探讨|讲座|科普|研学|公开课|培训|预约|招募|课程|演示|体验'

def object_action_signals(record: dict) -> set[str]:
    """Recall substantive object-level outcomes; do not imply verification."""
    rows = [record] + [r for r in record.get('discoveryReports', []) if isinstance(r, dict)]
    signals = set()
    for row in rows:
        # Retained discovery headlines are enough to trigger retrieval, not to
        # establish fact. A body/summary can add context within the same report.
        title = str(row.get('title') or row.get('representativeTitle') or '').lower()
        if re.search(NON_NEWS, title):
            continue
        content = ' '.join(str(row.get(k) or '') for k in ('title','representativeTitle','summary','body')).lower()
        routine_loan = re.search(ROUTINE_LOAN_RETURN, title) and not re.search(RESTITUTION_CONTEXT, title)
        if re.search(RETURN_OBJECT, content) and re.search(RETURN_ACTION, title) and not re.search(RETURN_NONACTION, title) and not routine_loan:
            signals.add('cultural_object_return_action')
        if re.search(CONSERVATION_OBJECT, content) and re.search(CONSERVATION_METHOD, content) and re.search(CONSERVATION_RESULT, title):
            signals.add('collection_conservation_outcome')
    return signals


def industry_signals(record: dict) -> set[str]:
    text = ' '.join(str(record.get(k) or '') for k in ('title','representativeTitle','summary','body')).lower()
    signals = object_action_signals(record)
    if re.search(SUBJECT,text):
        if re.search(r'遭窃|失窃|被盗|盗窃|遭劫|\b(?:stolen|theft|heist|burglary|looted)\b',text):
            signals.add('museum_security_event')
        if re.search(r'\b(?:resigns?|resigned|dismissed|appoints?|appointed|steps down|funding)\b|辞职|卸任|免职|任命|拨款|资金获批|\b(?:federal|government|restoration|capital|research|project) grants?\b|\b(?:awarded|receives?|secures?|gets?|wins?)\b.{0,35}\bgrants?\b',text):
            signals.add('museum_governance_action')
    if re.search(r'洞穴艺术|岩画|\b(?:cave art|rock art)\b',text) and re.search(r'新发现|发现.*(?:人类活动|年代|万年前)|\b(?:discover(?:y|ies|ed)?|uncovered|reveals?)\b',text):
        signals.add('archaeological_discovery_action')
    # Field discoveries often name the object and period without using the
    # literal word archaeology (e.g. "Roman-Era Mosaic Floor Unearthed").
    field_action = re.search(r"\b(?:excavated|unearthed|uncovered|found|discover(?:s|ed)?)\b", text)
    field_object = re.search(r"\b(?:burial platforms?|cemeter(?:y|ies)|mosaics?|pottery|settlements?|baths?|tombs?|game boards?|combs?)\b", text)
    period_or_archaeologist = re.search(r"\b(?:ancient|roman(?:-era)?|medieval|bronze age|neolithic|paleolithic|ottoman|archaeologists?)\b", text)
    if field_action and field_object and (period_or_archaeologist or 'burial platform' in text):
        signals.add('archaeological_discovery_action')
    return signals


def same_restoration_funding(current: dict, previous: dict) -> bool:
    """Conservative Chinese-headline bridge across geographic title prefixes.

Require a distinctive museum-name suffix, identical explicit amount/currency,
    restoration purpose and nearby dates. Other grant types remain unmerged.
    """
    from datetime import date
    from decimal import Decimal
    def facts(row):
        title = re.sub(r'\s+', '', str(row.get('title') or row.get('representativeTitle') or ''))
        title = re.sub(r'(?<=\d),(?=\d)', '', title)
        if re.search(r'取消|撤回|终止|削减|追加|新一轮|第二笔|再次|另获|另拨', title):
            return None
        institution = re.search(r'([\u4e00-\u9fff·]{2,40})(?:博物馆|博物院)', title)
        amount = re.search(r'(\d+(?:\.\d+)?)(万|亿)?(加元|美元|英镑|欧元|人民币)', title)
        if not institution or not amount or not re.search(r'修复|修缮|修缮工程', title) or not re.search(r'拨款|资金|获资助', title):
            return None
        value=Decimal(amount[1])*{'万':10000,'亿':100000000,None:1}[amount[2]]
        return institution[1], value, amount[3]
    left,right=facts(current),facts(previous)
    if not left or not right or left[1:] != right[1:]:return False
    try:
        if abs((date.fromisoformat(current.get('publishedDate',''))-date.fromisoformat(previous.get('publishedDate',''))).days)>7:return False
    except (TypeError,ValueError):return False
    suffix=''
    for a,b in zip(reversed(left[0]),reversed(right[0])):
        if a!=b:break
        suffix=a+suffix
    # 五字专名，排除“历史/自然/国家”等通用馆名尾部。
    return len(suffix)>=5 and not re.search(r'历史|自然|国家|省立|市立|民族|文化',suffix)
