"""
团队费用管理演示的示例模拟 API

这是程序化工具调用 cookbook 中使用的领域特定 API。
它提供模拟工具，用于按员工职级获取团队成员信息、费用记录和预算限额。
"""

import json
import random
import time
from datetime import datetime, timedelta

# 配置
EXPENSE_LINE_ITEMS_PER_PERSON_MIN = 20
EXPENSE_LINE_ITEMS_PER_PERSON_MAX = 50
DELAY_MULTIPLIER = 0  # 调整此值可模拟 API 延迟


def get_team_members(department: str) -> str:
    """返回给定部门的团队成员列表。

    每位团队成员包含其 ID、姓名、角色、职级和联系方式。
    可使用此工具获取您想分析其费用的人员列表。

    参数：
        department：部门名称（例如 'engineering'、'sales'、'marketing'）。
            不区分大小写。

    返回：
        包含团队成员对象数组的 JSON 字符串，字段如下：
        - id：员工唯一标识符
        - name：全名
        - role：职位名称
        - level：员工职级（junior、mid、senior、staff、principal）
        - email：联系邮箱
        - department：部门名称
    """
    import time

    time.sleep(DELAY_MULTIPLIER * 0.1)

    department = department.lower()

    # 按部门划分的模拟团队数据
    teams = {
        "engineering": [
            {
                "id": "ENG001",
                "name": "Alice Chen",
                "role": "Senior Software Engineer",
                "level": "senior",
                "email": "alice.chen@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG002",
                "name": "Bob Martinez",
                "role": "Staff Engineer",
                "level": "staff",
                "email": "bob.martinez@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG003",
                "name": "Carol White",
                "role": "Software Engineer",
                "level": "mid",
                "email": "carol.white@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG004",
                "name": "David Kim",
                "role": "Principal Engineer",
                "level": "principal",
                "email": "david.kim@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG005",
                "name": "Emma Johnson",
                "role": "Junior Software Engineer",
                "level": "junior",
                "email": "emma.johnson@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG006",
                "name": "Frank Liu",
                "role": "Senior Software Engineer",
                "level": "senior",
                "email": "frank.liu@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG007",
                "name": "Grace Taylor",
                "role": "Software Engineer",
                "level": "mid",
                "email": "grace.taylor@company.com",
                "department": "engineering",
            },
            {
                "id": "ENG008",
                "name": "Henry Park",
                "role": "Staff Engineer",
                "level": "staff",
                "email": "henry.park@company.com",
                "department": "engineering",
            },
        ],
        "sales": [
            {
                "id": "SAL001",
                "name": "Irene Davis",
                "role": "Account Executive",
                "level": "mid",
                "email": "irene.davis@company.com",
                "department": "sales",
            },
            {
                "id": "SAL002",
                "name": "Jack Wilson",
                "role": "Senior Account Executive",
                "level": "senior",
                "email": "jack.wilson@company.com",
                "department": "sales",
            },
            {
                "id": "SAL003",
                "name": "Kelly Brown",
                "role": "Sales Development Rep",
                "level": "junior",
                "email": "kelly.brown@company.com",
                "department": "sales",
            },
            {
                "id": "SAL004",
                "name": "Leo Garcia",
                "role": "Regional Sales Director",
                "level": "staff",
                "email": "leo.garcia@company.com",
                "department": "sales",
            },
            {
                "id": "SAL005",
                "name": "Maya Patel",
                "role": "Account Executive",
                "level": "mid",
                "email": "maya.patel@company.com",
                "department": "sales",
            },
            {
                "id": "SAL006",
                "name": "Nathan Scott",
                "role": "VP of Sales",
                "level": "principal",
                "email": "nathan.scott@company.com",
                "department": "sales",
            },
        ],
        "marketing": [
            {
                "id": "MKT001",
                "name": "Olivia Thompson",
                "role": "Marketing Manager",
                "level": "senior",
                "email": "olivia.thompson@company.com",
                "department": "marketing",
            },
            {
                "id": "MKT002",
                "name": "Peter Anderson",
                "role": "Content Specialist",
                "level": "mid",
                "email": "peter.anderson@company.com",
                "department": "marketing",
            },
            {
                "id": "MKT003",
                "name": "Quinn Rodriguez",
                "role": "Marketing Coordinator",
                "level": "junior",
                "email": "quinn.rodriguez@company.com",
                "department": "marketing",
            },
            {
                "id": "MKT004",
                "name": "Rachel Lee",
                "role": "Director of Marketing",
                "level": "staff",
                "email": "rachel.lee@company.com",
                "department": "marketing",
            },
            {
                "id": "MKT005",
                "name": "Sam Miller",
                "role": "Social Media Manager",
                "level": "mid",
                "email": "sam.miller@company.com",
                "department": "marketing",
            },
        ],
    }

    if department not in teams:
        return json.dumps(
            {
                "error": f"未找到部门 '{department}'。可用部门：{', '.join(teams.keys())}"
            }
        )

    return json.dumps(teams[department], indent=2)


def get_expenses(employee_id: str, quarter: str) -> str:
    """返回给定员工在特定季度的所有费用明细。

    每条费用都包含完整的元数据：日期、类别、描述、金额、发票详情、
    审批链、商户信息等。员工每季度可能有几条到 150 条以上的费用明细，
    每条记录都包含用于审计和合规的大量元数据。

    参数：
        employee_id：员工唯一标识符（例如 'ENG001'、'SAL002'）
        quarter：季度标识（例如 'Q1'、'Q2'、'Q3'、'Q4'）

    返回：
        包含费用对象数组的 JSON 字符串，字段如下：
        - expense_id：费用唯一标识符
        - date：费用发生日期（ISO 格式）
        - category：费用类型（travel、meals、lodging、software、equipment 等）
        - description：费用详情
        - amount：金额（浮点数）
        - currency：币种代码（默认 'USD'）
        - status：审批状态（approved、pending、rejected）
        - receipt_url：已上传发票图片的 URL
        - approved_by：审批的经理或财务人员
        - store_name：商户或供应商名称
        - store_location：商户所在城市和州
        - reimbursement_date：费用报销时间（如适用）
        - payment_method：支付方式（corporate_card、personal_reimbursement）
        - project_code：项目或成本中心代码
        - notes：员工的说明或额外背景信息
    """

    time.sleep(DELAY_MULTIPLIER * 0.2)

    # 基于 employee_id 生成确定但多样化的费用数量
    random.seed(hash(employee_id + quarter))
    num_expenses = random.randint(
        EXPENSE_LINE_ITEMS_PER_PERSON_MIN, EXPENSE_LINE_ITEMS_PER_PERSON_MAX
    )

    # 季度日期范围
    quarter_dates = {
        "Q1": (datetime(2024, 1, 1), datetime(2024, 3, 31)),
        "Q2": (datetime(2024, 4, 1), datetime(2024, 6, 30)),
        "Q3": (datetime(2024, 7, 1), datetime(2024, 9, 30)),
        "Q4": (datetime(2024, 10, 1), datetime(2024, 12, 31)),
    }

    if quarter.upper() not in quarter_dates:
        return json.dumps({"error": f"无效的季度 '{quarter}'。必须为 Q1、Q2、Q3 或 Q4"})

    start_date, end_date = quarter_dates[quarter.upper()]

    # 费用类别和典型金额
    expense_categories = [
        ("travel", "Flight to client meeting", 400, 1500),
        ("travel", "Train ticket", 1000, 1500),
        ("travel", "Rental car", 1000, 1500),
        ("travel", "Taxi/Uber", 150, 200),
        ("travel", "Parking fee", 10, 50),
        ("lodging", "Hotel stay", 150, 1900),
        ("lodging", "Airbnb rental", 1000, 1950),
        ("meals", "Client dinner", 50, 250),
        ("meals", "Team lunch", 20, 100),
        ("meals", "Conference breakfast", 15, 40),
        ("meals", "Coffee meeting", 5, 25),
        ("software", "SaaS subscription", 10, 200),
        ("software", "API credits", 50, 500),
        ("equipment", "Monitor", 200, 800),
        ("equipment", "Keyboard", 50, 200),
        ("equipment", "Webcam", 50, 150),
        ("equipment", "Headphones", 100, 300),
        ("conference", "Conference ticket", 500, 2500),
        ("conference", "Workshop registration", 200, 1000),
        ("office", "Office supplies", 10, 100),
        ("office", "Books", 20, 80),
        ("internet", "Mobile data", 30, 100),
        ("internet", "WiFi hotspot", 20, 60),
    ]

    # 用于审批的经理姓名
    managers = [
        "Sarah Johnson",
        "Michael Chen",
        "Emily Rodriguez",
        "David Park",
        "Jennifer Martinez",
    ]

    # 按类别划分的商户/供应商名称
    merchants = {
        "travel": [
            "United Airlines",
            "Delta",
            "American Airlines",
            "Southwest",
            "Enterprise Rent-A-Car",
        ],
        "lodging": ["Marriott", "Hilton", "Hyatt", "Airbnb", "Holiday Inn"],
        "meals": ["Olive Garden", "Starbucks", "The Capital Grille", "Chipotle", "Panera Bread"],
        "software": ["AWS", "GitHub", "Linear", "Notion", "Figma"],
        "equipment": ["Amazon", "Best Buy", "Apple Store", "B&H Photo", "Newegg"],
        "conference": ["EventBrite", "WWDC", "AWS re:Invent", "Google I/O", "ReactConf"],
        "office": ["Staples", "Office Depot", "Amazon", "Target"],
        "internet": ["Verizon", "AT&T", "T-Mobile", "Comcast"],
    }

    # 商户所在的城市（美国）
    cities = [
        "San Francisco, CA",
        "New York, NY",
        "Austin, TX",
        "Seattle, WA",
        "Boston, MA",
        "Chicago, IL",
        "Denver, CO",
        "Los Angeles, CA",
        "Portland, OR",
        "Miami, FL",
    ]

    # 项目代码
    project_codes = [
        "PROJ-1001",
        "PROJ-1002",
        "PROJ-2001",
        "DEPT-ENG",
        "DEPT-OPS",
        "CLIENT-A",
        "CLIENT-B",
    ]

    # 费用说明模板
    justifications = {
        "travel": [
            "Client meeting to discuss Q4 roadmap and requirements",
            "On-site visit for infrastructure review and planning",
            "Conference attendance for professional development",
            "Team offsite for strategic planning session",
            "Customer presentation and product demo",
        ],
        "lodging": [
            "Hotel for multi-day client visit",
            "Accommodation during conference attendance",
            "Extended stay for project implementation",
            "Lodging for team collaboration week",
        ],
        "meals": [
            "Client dinner discussing partnership opportunities",
            "Team lunch during sprint planning",
            "Breakfast meeting with stakeholders",
            "Working dinner during crunch period",
        ],
        "software": [
            "Required tool for development workflow",
            "API credits for production workload",
            "Team collaboration platform subscription",
            "Design and prototyping tool license",
        ],
        "equipment": [
            "Replacing failed hardware",
            "Upgraded monitor for productivity",
            "Required for remote work setup",
            "Better equipment for video calls",
        ],
        "conference": [
            "Professional development - learning new technologies",
            "Networking with industry leaders and potential partners",
            "Presenting company work at industry event",
            "Training workshop for certification",
        ],
        "office": [
            "Supplies for home office setup",
            "Reference materials for project work",
            "Team whiteboarding supplies",
        ],
        "internet": [
            "Mobile hotspot for reliable connectivity",
            "Upgraded internet for remote work",
            "International data plan for travel",
        ],
    }

    expenses = []
    for i in range(num_expenses):
        category, desc_template, min_amt, max_amt = random.choice(expense_categories)

        # 在季度内生成随机日期
        days_diff = (end_date - start_date).days
        random_days = random.randint(0, days_diff)
        expense_date = start_date + timedelta(days=random_days)

        # 生成金额
        amount = round(random.uniform(min_amt, max_amt), 2)

        # 状态（大多数为已批准）
        status = random.choices(["approved", "pending", "rejected"], weights=[0.85, 0.10, 0.05])[0]

        # 生成额外的元数据
        approved_by = random.choice(managers) if status == "approved" else None
        store_name = random.choice(merchants.get(category, ["Unknown Merchant"]))
        store_location = random.choice(cities)
        payment_method = random.choice(["corporate_card", "personal_reimbursement"])
        project_code = random.choice(project_codes)
        notes = random.choice(justifications.get(category, ["Business expense"]))

        # 对于已批准的费用，报销日期为费用日期后 15-30 天
        reimbursement_date = None
        if status == "approved" and payment_method == "personal_reimbursement":
            reimb_days = random.randint(15, 30)
            reimbursement_date = (expense_date + timedelta(days=reimb_days)).strftime("%Y-%m-%d")

        expenses.append(
            {
                "expense_id": f"{employee_id}_{quarter}_{i:03d}",
                "date": expense_date.strftime("%Y-%m-%d"),
                "category": category,
                "description": desc_template,
                "amount": amount,
                "currency": "USD",
                "status": status,
                "receipt_url": f"https://receipts.company.com/{employee_id}/{quarter}/{i:03d}.pdf",
                "approved_by": approved_by,
                "store_name": store_name,
                "store_location": store_location,
                "reimbursement_date": reimbursement_date,
                "payment_method": payment_method,
                "project_code": project_code,
                "notes": notes,
            }
        )

    # 按日期排序
    expenses.sort(key=lambda x: x["date"])

    return json.dumps(expenses, indent=2)


def get_custom_budget(user_id: str) -> str:
    """获取特定员工的自定义季度差旅预算。

    大多数员工的标准季度差旅预算为 5,000 美元。但部分员工因其岗位需求
    而拥有自定义预算例外。此函数用于检查某位员工是否被分配了自定义预算。

    参数：
        user_id：员工唯一标识符（例如 'ENG001'、'SAL002'）

    返回：
        JSON 字符串，包含：
        - user_id：员工标识符
        - has_custom_budget：布尔值，表示是否存在自定义预算
        - travel_budget：季度差旅预算金额（自定义或标准 5,000 美元）
        - reason：自定义预算的说明（如适用）
        - currency：币种代码（默认 'USD'）
    """
    time.sleep(DELAY_MULTIPLIER * 0.05)

    # 拥有自定义预算例外的员工
    custom_budgets = {
        "ENG002": {
            "user_id": "ENG002",
            "has_custom_budget": True,
            "travel_budget": 8000,
            "reason": "Staff engineer with regular client site visits",
            "currency": "USD",
        },
        "ENG004": {
            "user_id": "ENG004",
            "has_custom_budget": True,
            "travel_budget": 12000,
            "reason": "Principal engineer leading distributed team across multiple offices",
            "currency": "USD",
        },
        "SAL004": {
            "user_id": "SAL004",
            "has_custom_budget": True,
            "travel_budget": 15000,
            "reason": "Regional sales director covering west coast territory",
            "currency": "USD",
        },
        "SAL006": {
            "user_id": "SAL006",
            "has_custom_budget": True,
            "travel_budget": 20000,
            "reason": "VP of Sales with extensive client travel requirements",
            "currency": "USD",
        },
        "MKT004": {
            "user_id": "MKT004",
            "has_custom_budget": True,
            "travel_budget": 10000,
            "reason": "Director of Marketing attending industry conferences and partner meetings",
            "currency": "USD",
        },
    }

    # 检查用户是否有自定义预算
    if user_id in custom_budgets:
        return json.dumps(custom_budgets[user_id], indent=2)

    # 返回标准预算
    return json.dumps(
        {
            "user_id": user_id,
            "has_custom_budget": False,
            "travel_budget": 5000,
            "reason": "Standard quarterly travel budget",
            "currency": "USD",
        },
        indent=2,
    )


# 获取所有可用工具的辅助函数
def get_expense_tools():
    """返回所有费用管理工具的列表，供 Claude API 使用。"""
    return [get_team_members, get_expenses, get_custom_budget]


if __name__ == "__main__":
    # 演示自定义预算检查的示例用法
    print("=== 团队费用分析示例 ===\n")

    # 获取团队成员
    team = json.loads(get_team_members("engineering"))

    exceeded_standard = []
    for member in team[:5]:  # Just check first 5 for demo
        print(f"正在检查 {member['name']} 的费用...")

        # 获取此人的费用（可能有 100 条以上明细）
        expenses = json.loads(get_expenses(member["id"], "Q3"))

        # 计算差旅费用总额
        travel_total = sum(
            exp["amount"]
            for exp in expenses
            if exp["status"] == "approved" and exp["category"] in ["travel", "lodging"]
        )

        print(f"  - 找到 {len(expenses)} 条费用明细")
        print(f"  - 已批准的差旅费用总额：${travel_total:,.2f}")

        # 对照 5,000 美元标准预算检查
        if travel_total > 5000:
            print("  ⚠️  超出 5,000 美元标准预算")
            # 现在检查他们是否有自定义预算例外
            custom = json.loads(get_custom_budget(member["id"]))
            print(f"  - 自定义预算：${custom['travel_budget']:,}")

            if travel_total > custom["travel_budget"]:
                print("  ❌ 违规：超出自定义预算！")
                exceeded_standard.append(
                    {
                        "name": member["name"],
                        "spent": travel_total,
                        "custom_limit": custom["travel_budget"],
                    }
                )
            else:
                print("  ✅ 在自定义预算限额之内")
        print()

    print("\n=== 汇总：超出自定义预算的员工 ===")
    print(json.dumps(exceeded_standard, indent=2))
