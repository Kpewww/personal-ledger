"""常见商户名单：一看名字就知道类别的连锁店，直接归类，不用再问模型（省 OpenAI 用量）。

- 只放公开的连锁品牌名，不放本人的私人商户；本人自己的商户写在环境变量 LEDGER_MERCHANT_RULES(_EXTRA) 里，优先于这里。
- 关键词按整词匹配（“SHELL” 不会命中 “EGGSHELL”），先列出的先命中。
- 格式同商户规则：`关键词=类别[:餐饮渠道][@<金额]`。

多用途商户（MULTI_USE）：同一个名字可能是饮料零食、加油或日用品（例如 7-Eleven、Costco、Target）。
模型只看名字也判断不了，所以不送去联网识别；按银行给的类别和小额规则归类，在明细里标明“多用途商户”，
有订单收据时按收据逐项拆分。
"""

DIRECTORY = ";".join([
    # 7-Eleven 小额基本是买饮料，算进餐饮的“甜品茶饮”（含饮料）；大额按银行类别（常见是加油）
    "7-ELEVEN=dining:treats@<15", "7-11=dining:treats@<15", "7 ELEVEN=dining:treats@<15",
    # 外卖平台（要排在打车之前）
    "UBER EATS=dining:delivery", "DOORDASH=dining:delivery", "GRUBHUB=dining:delivery", "CAVIAR=dining:delivery",
    # 咖啡、甜品、饮料
    "STARBUCKS=dining:treats", "DUNKIN=dining:treats", "PEET'S=dining:treats", "PEETS COFFEE=dining:treats",
    "TIM HORTONS=dining:treats", "BLUE BOTTLE=dining:treats", "DUTCH BROS=dining:treats",
    "KRISPY KREME=dining:treats", "BASKIN ROBBINS=dining:treats", "COLD STONE=dining:treats",
    "GONG CHA=dining:treats", "KUNG FU TEA=dining:treats", "TIGER SUGAR=dining:treats", "SHARETEA=dining:treats",
    "CHATIME=dining:treats", "HEYTEA=dining:treats", "PARIS BAGUETTE=dining:treats", "85C BAKERY=dining:treats",
    "TOUS LES JOURS=dining:treats", "JAMBA=dining:treats",
    # 连锁餐厅
    "MCDONALD'S=dining:restaurant", "MCDONALDS=dining:restaurant", "CHIPOTLE=dining:restaurant",
    "CHICK-FIL-A=dining:restaurant", "PANDA EXPRESS=dining:restaurant", "TACO BELL=dining:restaurant",
    "WENDY'S=dining:restaurant", "BURGER KING=dining:restaurant", "IN-N-OUT=dining:restaurant",
    "FIVE GUYS=dining:restaurant", "SHAKE SHACK=dining:restaurant", "PANERA=dining:restaurant",
    "DOMINO'S=dining:restaurant", "PIZZA HUT=dining:restaurant", "KFC=dining:restaurant",
    "POPEYES=dining:restaurant", "SWEETGREEN=dining:restaurant", "CAVA=dining:restaurant",
    "JOLLIBEE=dining:restaurant", "DIN TAI FUNG=dining:restaurant", "HAIDILAO=dining:restaurant",
    "RAISING CANE'S=dining:restaurant", "WINGSTOP=dining:restaurant", "QDOBA=dining:restaurant",
    "JERSEY MIKE'S=dining:restaurant", "JIMMY JOHN'S=dining:restaurant", "OLIVE GARDEN=dining:restaurant",
    # 超市
    "TRADER JOE'S=groceries", "TRADER JOES=groceries", "WHOLE FOODS=groceries", "SAFEWAY=groceries",
    "H MART=groceries", "99 RANCH=groceries", "T&T SUPERMARKET=groceries", "ALDI=groceries", "WEGMANS=groceries",
    "PUBLIX=groceries", "SPROUTS=groceries", "WEEE=groceries", "GIANT EAGLE=groceries", "STOP & SHOP=groceries",
    "MARKET BASKET=groceries", "HANNAFORD=groceries", "FOOD LION=groceries", "RALPHS=groceries",
    # 加油、打车、交通
    "SHELL OIL=transport", "SHELL SERVICE=transport", "CHEVRON=transport", "EXXON=transport", "EXXONMOBIL=transport",
    "ARCO=transport", "SUNOCO=transport", "VALERO=transport", "MARATHON PETRO=transport", "LYFT=transport",
    "UBER TRIP=transport", "MTA=transport", "BART=transport", "CLIPPER=transport", "AMTRAK=travel",
    # 健身
    "PLANET FITNESS=fitness", "EQUINOX=fitness", "LA FITNESS=fitness", "ORANGETHEORY=fitness", "CRUNCH FITNESS=fitness",
    # 旅行
    "AIRBNB=travel", "MARRIOTT=travel", "HILTON=travel", "HYATT=travel", "EXPEDIA=travel",
    "DELTA AIR=travel", "UNITED AIRLINES=travel", "AMERICAN AIRLINES=travel", "SOUTHWEST AIRLINES=travel",
    "JETBLUE=travel", "ALASKA AIRLINES=travel",
    # 软件和 AI 订阅（类别“订阅”）
    "CHATGPT=subscriptions", "OPENAI=subscriptions", "ANTHROPIC=subscriptions", "CLAUDE AI=subscriptions",
    "CLAUDE SUBSCRIPTION=subscriptions", "LEETCODE=subscriptions", "FIREFLIES=subscriptions",
    "GITHUB=subscriptions", "CURSOR AI=subscriptions", "PERPLEXITY=subscriptions", "MIDJOURNEY=subscriptions",
    "NOTION LABS=subscriptions", "GRAMMARLY=subscriptions", "DROPBOX=subscriptions", "1PASSWORD=subscriptions",
    # 话费
    "T-MOBILE=phone", "VERIZON WIRELESS=phone", "MINT MOBILE=phone",
    # 购物
    "BEST BUY=shopping", "IKEA=shopping", "UNIQLO=shopping", "HOME DEPOT=shopping", "LOWE'S=shopping",
])

# 同一个名字可能是不同用途的商户：不送模型识别，明细里标明，有收据按收据拆
MULTI_USE = (
    "7-ELEVEN", "7-11", "7 ELEVEN", "COSTCO", "WALMART", "WAL-MART", "TARGET", "AMAZON", "AMZN",
    "CVS", "WALGREENS", "SAM'S CLUB", "SAMS CLUB", "BJ'S WHOLESALE", "CIRCLE K", "WAWA", "SHEETZ",
    "SPEEDWAY", "KROGER", "MEIJER", "DUANE READE", "RITE AID",
)
