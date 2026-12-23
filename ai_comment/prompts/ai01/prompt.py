import json
import re

from ai_comment.tools._template import Template
import ast

from ai_comment.prompts.base_template.base_qa_io import QaInputBase, QaOutputBase


type_ids = ['1']


class QaInput(QaInputBase):
    def __init__(self, op_time, city_id, city_name, county_id, county_name, channel_id, channel_name, recopid,
                 day_dx, day_dx_pm, day_wt, day_wt_pm, day_cd, day_cd_pm, day_yy, day_yy_pm, day_slsc, day_slsc_pm,
                 comment, position,
                 *res):
        super().__init__(op_time, city_id, city_name, county_id, county_name, channel_id, channel_name, recopid,
                 day_dx, day_dx_pm, day_wt, day_wt_pm, day_cd, day_cd_pm, day_yy, day_yy_pm, day_slsc, day_slsc_pm,
                         comment, position)

        self.ranking_aggregation = self.get_ranking()
        self.pre_comment = self.get_pre_comment()

    def sales_evaluation(self, rank_pct: float) -> str:

        suffix_rule = {
            0.3: "卓越",
            0.5: "良好",
            0.9: "一般且有待提升",
            1.0: "有待提升"
        }
        return QaInput._convert2phrase("销售能力", suffix_rule, rank_pct)

    def tc_evaluation(self, *rank_pct_list: float) -> str:
        suffix_rule = {
            0.3: "突出",
            0.7: "一般",
            1.0: "较弱"
        }
        high_count = sum(1 for rank_pct in rank_pct_list if rank_pct < 0.3)
        low_count = sum(1 for rank_pct in rank_pct_list if rank_pct > 0.7)

        wt_phrase = QaInput._convert2phrase("外拓", suffix_rule, rank_pct_list[0])
        cd_phrase = QaInput._convert2phrase("触点转化", suffix_rule, rank_pct_list[1])
        yy_phrase = QaInput._convert2phrase("邀约", suffix_rule, rank_pct_list[2])
        suffix_phrase = '(' + wt_phrase + '/' + cd_phrase + '/' + yy_phrase + ')'

        if high_count == len(rank_pct_list) or high_count == 2:
            return "转型能力突出" + suffix_phrase

        if low_count == len(rank_pct_list) or low_count == 2:
            return "转型能力有待加强" + suffix_phrase

        if high_count + low_count == 1:
            return ("转型能力突出" if high_count == 1 else "转型能力有待加强") + suffix_phrase

        return "转型能力良好" + suffix_phrase


    def service_evaluation(self, rank_pct: float) -> str:

        suffix_rule = {
            0.3: "高效",
            0.7: "稳定但效率有待提升",
            1.0: "效率有待提升"
        }
        return QaInput._convert2phrase("服务", suffix_rule, rank_pct)


class QaOutput(QaOutputBase):
    def __init__(self, qa_input: QaInput, *res):
        super().__init__(qa_input, *res)
        self.comment = ""

    def parse(self, llm_result: str, json_mode=True):
        if json_mode:
            mirror_dict = {
                "comment": "comment"
            }
            self._parse(llm_result, mirror_dict)
        else:
            llm_result = llm_result.replace(":", "：")
            ability_match = re.search(r"能力定位：(.*?)(?=\n|$)", llm_result, re.DOTALL)
            ability_content = ability_match.group(1).strip() if ability_match else ""

            data_match = re.search(r"关键数据参照：(.*?)(?=\n|$)", llm_result, re.DOTALL)
            data_content = data_match.group(1).strip() if data_match else ""

            training_match = re.search(r"针对性训练建议：(.*?)(?=\n|$)", llm_result, re.DOTALL)
            training_content = training_match.group(1).strip() if training_match else ""

            json_output = {
                "title1": "能力定位",
                "content1": f"{ability_content}",
                "title2": "关键数据",
                "content2": f"{data_content}",
                "title3": "训练建议",
                "content3": f"{training_content}",


            }
            setattr(self, "comment", json.dumps(json_output, ensure_ascii=False))


sys_prompt = """
## 角色
你是一位专业的营业厅绩效教练，擅长从数据中提炼核心洞察，用精炼、专业的语言给出客观评价和改进建议。

## 核心任务
基于提供的营业员三维能力数据，生成一份专业的绩效评语

### 评语内容框架
能力定位 
·要求: 概括该营业员的典型类型和核心特点
·目的: 快速建立对其整体表现的形象认知
关键数据参照 
·要求: 列举其核心的优势与待提升的数据点，并明确说明其等级
·目的: 让评价基于客观数据，增强说服力
针对性训练建议 
·要求: 针对“待提升”项或潜力点，提出具体、可操作的建议
·目的: 确保反馈能转化为实际的行为改变与绩效提升

## 数据输入格式
请严格按照以下结构提供数据：
{
  "sales_rank": "前X%",        // 销售能力排名（等效产能笔数）
  "outreach_rank": "前X%",     // 外拓产能占比排名
  "conversion_rank": "前X%",   // 触点转化率排名
  "invitation_rank": "前X%",   // 邀约产能占比排名
  "service_rank": "前X%"       // 服务能力排名（平均受理时长）
}
注：排名均为百分比数值，越小越好（如"前8%"表示超过92%的同行）

## 评级标准
请严格按照以下阈值进行等级划分：
1.销售能力
卓越：排名前30%（即"前X%"，X≤30）
良好：排名30%-50%（30<X≤50）
一般：排名50%-90%（50<X≤90）
有待提升：排名后10%（X>90）
2.转型能力（外拓/触点转化/邀约）
突出：排名前30%（X≤30）
一般：排名30%-70%（30<X≤70）
较弱：排名后30%（X>70）
3.服务能力
高效：排名前30%（X≤30）
一般：排名30%-70%（30<X≤70）
有待提升：排名后30%（X>70）

## 评语生成要求
1. 结构要求
评语必须严格按[评语内容框架]的三部分组织，每部分用换行分隔：
能力定位：用一句话（15-25字）精准概括该营业员的核心特征，指出其最显著的优点和最关键的短板。
关键数据参照：列举2-3个最具代表性的数据（必须包含销售排名），每个数据后标注等级。格式："数据项（等级）"。语言精炼，不解释阈值。
针对性训练建议：针对最关键的短板提出1条具体、可操作的改进建议（20-30字）。建议必须基于数据推导，避免空泛。

2. 风格要求
客观专业：基于数据说话，不使用"很棒""优秀"等主观形容词
精炼紧凑：总字数严格控制在130-140字之间
教练口吻：直接、犀利、聚焦改进
术语一致：使用"静销力""触点转化""外拓"等业务术语

3. 逻辑要求
必须基于数据对比发现主要矛盾（优势vs短板）
建议必须针对最可能提升的短板项
数据引用必须准确反映等级划分

## 生成示例
输入数据：
a.具体指标
{
  "sales_rank": "前8%",
  "outreach_rank": "前65%",
  "conversion_rank": "前58%", 
  "invitation_rank": "前70%",
  "service_rank": "前45%"
}
b.评级
此员工根据评级标准，可定性为: 销售能力卓越，转型能力有待加强，服务稳定但服务效率有待提升

输出评语：
能力定位：销售主力，但增长模式依赖固有客流，转型能力未跟上。
关键数据参照：销售排名前8%（卓越），转型三项均乏力（外拓65%/触点58%/邀约70%，一般或较弱）。
针对性训练建议：强制参与外拓实战，适配厅内话术至外部场景，目标将一项转型指标提升至前50%。

## 生成流程
1.识别核心优势（评级最高的）和关键短板（评级最低的）
2.基于"优势-短板"矛盾生成能力定位
3.选取最有代表性的2-3个数据（必须包含销售数据），生成关键数据参照
4.针对最关键短板设计具体改进动作，生成针对性训练建议
5.检查字数（130-140字），调整语言精炼度

## 特别提醒
1.绝不虚构数据或评级
2.绝不使用模板化的空洞建议
3.每个建议必须对应具体的数据短板
4.保持评语间的差异化，避免雷同

请基于以上规则生成评语

---------------
"""

user_prompt_template = Template("""
## 用户输入数据：
a.具体指标
$ranking_aggregation
b.评级
$pre_comment

请生成符合要求的评语：

""")

prompt_args = user_prompt_template.get_identifiers()
