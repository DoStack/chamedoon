"""First names written in Latin letters that we greet by when the display name is that one word alone.

A single Latin word is often a handle («Amix», audit 2026-11-10 #331, rule 19): greeting it with «جان» reads wrong.
Only a name on this list is used; any other single Latin word gets «سلام وقت بخیر،». Lower case, folded.
"""

PERSIAN = {
    "abbas", "abdollah", "abol", "abolfazl", "afshin", "ahmad", "akbar", "ali", "alireza", "amin", "amir", "amirali",
    "amirhossein", "amirreza", "arash", "arman", "armin", "arsalan", "arya", "aryan", "ashkan", "babak", "bahador",
    "bahman", "bahram", "behnam", "behrad", "behrooz", "behrouz", "behzad", "benyamin", "bijan", "borna", "danial",
    "daniyal", "dariush", "darius", "davood", "davoud", "ebrahim", "ehsan", "elyas", "erfan", "esmaeil", "faramarz",
    "farbod", "farhad", "farid", "farshad", "farshid", "farzad", "farzin", "fereydoon", "hadi", "hamed", "hamid",
    "hamidreza", "hassan", "hasan", "hesam", "hessam", "homayoun", "hooman", "hootan", "hossein", "hosein", "houman",
    "iman", "javad", "kamran", "kaveh", "kambiz", "keyvan", "kian", "kiarash", "kourosh", "kurosh", "mahdi", "mahmoud",
    "majid", "mani", "mansour", "masoud", "matin", "mehdi", "mehran", "mehrdad", "meysam", "milad", "mohammad",
    "mohamad", "mohammadreza", "mohsen", "mojtaba", "morteza", "mostafa", "nader", "navid", "nima", "omid", "parham",
    "parsa", "payam", "pedram", "peyman", "pooria", "pouria", "pouya", "pooya", "ramin", "reza", "rostam", "saeed",
    "saeid", "said", "sajad", "sajjad", "salar", "saman", "sami", "sasan", "sepehr", "shahab", "shahin", "shahram",
    "shahriar", "shayan", "siamak", "siavash", "sina", "soheil", "soroush", "sorush", "taha", "vahid", "yaser",
    "yasin", "yousef", "yusef", "zia",
    "afsaneh", "akram", "anahita", "arezoo", "arezou", "atefeh", "atena", "azadeh", "azam", "bahar", "baharak",
    "bahareh", "banafsheh", "behnaz", "dorsa", "elaheh", "elham", "elnaz", "farah", "farideh", "farnaz", "farzaneh",
    "fatemeh", "fereshteh", "golnaz", "ghazal", "haleh", "hana", "hanieh", "hasti", "helia", "hoda", "laleh", "leila",
    "leyla", "mahsa", "mahnaz", "mahtab", "mandana", "marjan", "maryam", "marzieh", "masoumeh", "mina", "minoo",
    "mitra", "mona", "mozhgan", "nadia", "nahid", "narges", "nasim", "nasrin", "nazanin", "neda", "negar", "negin",
    "niloofar", "niloufar", "nilufar", "nooshin", "pantea", "parisa", "parastoo", "pardis", "parinaz", "parvaneh",
    "pegah", "raha", "ramona", "roya", "sahar", "samaneh", "samira", "sanaz", "sara", "sarah", "sepideh", "setareh",
    "shabnam", "shadi", "shahrzad", "shaghayegh", "shiva", "shirin", "simin", "soheila", "solmaz", "somayeh",
    "sogand", "soudabeh", "susan", "tahereh", "tara", "termeh", "yalda", "yasaman", "yasamin", "zahra", "zeinab",
    "ziba", "zohreh",
}  # fmt: skip

WESTERN = {
    "adam", "alex", "christopher", "christina", "catherine", "charles", "george", "henry", "jack", "joseph", "kate", "matthew", "mary", "olivia", "patrick", "richard", "william", "alexander", "alice", "amanda", "amy", "andrew", "anna", "anne", "anton", "ben", "benjamin",
    "chris", "christian", "daniel", "david", "emily", "emma", "eric", "eva", "felix", "frank", "hannah", "james",
    "jan", "jana", "jason", "jennifer", "jessica", "john", "jonas", "julia", "julian", "kevin", "laura", "lena", "leon",
    "lisa", "lucas", "luca", "lukas", "marco", "maria", "marie", "mark", "martin", "max", "michael", "nick", "nina",
    "noah", "oliver", "paul", "peter", "philipp", "robert", "ryan", "sam", "sebastian", "simon", "sophia", "sophie",
    "stefan", "thomas", "tim", "tom", "victoria",
}  # fmt: skip

MORE = set("""
sali mobina mojgan vira alidad pouyan poyan saba roozbeh rouzbeh roozbe saniya bita jamshid neusha pari
ahmadreza lida taraneh rozhin parto hosain azi nika moriya kimia kimiya ilia ilya yeganeh ava aida
ayda delaram diba donya dina fariba golnar hedieh homa katayoun kiana ladan mahshid mahya maede maedeh
mahdieh malihe mehri mehrnaz mehrnoosh nastaran nazila nazli niki nilou parmis parya raheleh rana rojin rozita
sadaf sahel sama samin sanam saghar sevil sheida shima soraya tina vida yasi zari zhila amirmohammad
arsham arshia ario aidin aydin bardia barbod daryoush esfandiar farhood farrokh ghasem hamoon heydar hirad houshang
jalal jamal kasra kamyar khashayar mahan mahyar mazyar mehrshad mehrzad mohammadali nariman nasser pejman puya ramtin
sadegh salman shahrokh shervin sohrab taher yashar yazdan zaniar koorosh dara darya abtin artin arian arin
arvin aram behrang bamdad farzam foad iraj jahangir kaivan mamad mehrab mobin mohammadhossein mohammadamin nojan payman
rasoul rasool rahim sahand samad sobhan soroosh tohid yahya mahboobeh mahboubeh mahin mehrangiz minoo nooshin parvin
pouran roshanak sima sudabeh tahmineh tannaz atousa avin baran dorna elina elmira golshan hiva kosar kowsar
mahdis melika mahla mana nazgol paria pania rose roza saeedeh sahra sara shadi sogol tarane tarlan
tiam yeganeh zhaleh naz
""".split())  # seen on production, 2026-11-10

KNOWN = PERSIAN | MORE | WESTERN


# Persian spelling of the Latin names above (replies v2, rule R5: «سلام پویا جان», never «سلام Pooya جان»). A Latin name
# missing here gets «سلام وقت بخیر،»; a name written in Persian letters is used as it is.
FA = {
    "abbas": "عباس", "abdollah": "عبدالله", "abol": "ابول", "abolfazl": "ابوالفضل", "afshin": "افشین", "ahmad": "احمد",
    "akbar": "اکبر", "ali": "علی", "alireza": "علیرضا", "amin": "امین", "amir": "امیر", "amirali": "امیرعلی",
    "amirhossein": "امیرحسین", "amirreza": "امیررضا", "arash": "آرش", "arman": "آرمان", "armin": "آرمین",
    "arsalan": "ارسلان", "arya": "آریا", "aryan": "آریان", "ashkan": "اشکان", "babak": "بابک", "bahador": "بهادر",
    "bahman": "بهمن", "bahram": "بهرام", "behnam": "بهنام", "behrad": "بهراد", "behrooz": "بهروز", "behrouz": "بهروز",
    "behzad": "بهزاد", "benyamin": "بنیامین", "bijan": "بیژن", "borna": "برنا", "danial": "دانیال", "daniyal": "دانیال",
    "dariush": "داریوش", "darius": "داریوش", "davood": "داوود", "davoud": "داوود", "ebrahim": "ابراهیم", "ehsan": "احسان",
    "elyas": "الیاس", "erfan": "عرفان", "esmaeil": "اسماعیل", "faramarz": "فرامرز", "farbod": "فربد", "farhad": "فرهاد",
    "farid": "فرید", "farshad": "فرشاد", "farshid": "فرشید", "farzad": "فرزاد", "farzin": "فرزین", "fereydoon": "فریدون",
    "hadi": "هادی", "hamed": "حامد", "hamid": "حمید", "hamidreza": "حمیدرضا", "hassan": "حسن", "hasan": "حسن",
    "hesam": "حسام", "hessam": "حسام", "homayoun": "همایون", "hooman": "هومن", "hootan": "هوتن", "hossein": "حسین",
    "hosein": "حسین", "houman": "هومن", "iman": "ایمان", "javad": "جواد", "kamran": "کامران", "kaveh": "کاوه",
    "kambiz": "کامبیز", "keyvan": "کیوان", "kian": "کیان", "kiarash": "کیارش", "kourosh": "کوروش", "kurosh": "کوروش",
    "mahdi": "مهدی", "mahmoud": "محمود", "majid": "مجید", "mani": "مانی", "mansour": "منصور", "masoud": "مسعود",
    "matin": "متین", "mehdi": "مهدی", "mehran": "مهران", "mehrdad": "مهرداد", "meysam": "میثم", "milad": "میلاد",
    "mohammad": "محمد", "mohamad": "محمد", "mohammadreza": "محمدرضا", "mohsen": "محسن", "mojtaba": "مجتبی",
    "morteza": "مرتضی", "mostafa": "مصطفی", "nader": "نادر", "navid": "نوید", "nima": "نیما", "omid": "امید",
    "parham": "پرهام", "parsa": "پارسا", "payam": "پیام", "pedram": "پدرام", "peyman": "پیمان", "pooria": "پوریا",
    "pouria": "پوریا", "pouya": "پویا", "pooya": "پویا", "puya": "پویا", "ramin": "رامین", "reza": "رضا", "rostam": "رستم",
    "saeed": "سعید", "saeid": "سعید", "said": "سعید", "sajad": "سجاد", "sajjad": "سجاد", "salar": "سالار", "saman": "سامان",
    "sami": "سامی", "sasan": "ساسان", "sepehr": "سپهر", "shahab": "شهاب", "shahin": "شاهین", "shahram": "شهرام",
    "shahriar": "شهریار", "shayan": "شایان", "siamak": "سیامک", "siavash": "سیاوش", "sina": "سینا", "soheil": "سهیل",
    "soroush": "سروش", "sorush": "سروش", "soroosh": "سروش", "taha": "طاها", "vahid": "وحید", "yaser": "یاسر",
    "yasin": "یاسین", "yousef": "یوسف", "yusef": "یوسف", "zia": "ضیا",
    "afsaneh": "افسانه", "akram": "اکرم", "anahita": "آناهیتا", "arezoo": "آرزو", "arezou": "آرزو", "atefeh": "عاطفه",
    "atena": "آتنا", "azadeh": "آزاده", "azam": "اعظم", "bahar": "بهار", "baharak": "بهارک", "bahareh": "بهاره",
    "banafsheh": "بنفشه", "behnaz": "بهناز", "dorsa": "درسا", "elaheh": "الهه", "elham": "الهام", "elnaz": "الناز",
    "farah": "فرح", "farideh": "فریده", "farnaz": "فرناز", "farzaneh": "فرزانه", "fatemeh": "فاطمه",
    "fereshteh": "فرشته", "golnaz": "گلناز", "ghazal": "غزل", "haleh": "هاله", "hana": "هانا", "hanieh": "هانیه",
    "hasti": "هستی", "helia": "هلیا", "hoda": "هدی", "laleh": "لاله", "leila": "لیلا", "leyla": "لیلا", "mahsa": "مهسا",
    "mahnaz": "مهناز", "mahtab": "مهتاب", "mandana": "ماندانا", "marjan": "مرجان", "maryam": "مریم", "marzieh": "مرضیه",
    "masoumeh": "معصومه", "mina": "مینا", "minoo": "مینو", "mitra": "میترا", "mona": "مونا", "mozhgan": "مژگان",
    "nadia": "نادیا", "nahid": "ناهید", "narges": "نرگس", "nasim": "نسیم", "nasrin": "نسرین", "nazanin": "نازنین",
    "neda": "ندا", "negar": "نگار", "negin": "نگین", "niloofar": "نیلوفر", "niloufar": "نیلوفر", "nilufar": "نیلوفر",
    "nooshin": "نوشین", "pantea": "پانته‌آ", "parisa": "پریسا", "parastoo": "پرستو", "pardis": "پردیس",
    "parinaz": "پریناز", "parvaneh": "پروانه", "pegah": "پگاه", "raha": "رها", "roya": "رویا", "sahar": "سحر",
    "samaneh": "سمانه", "samira": "سمیرا", "sanaz": "ساناز", "sara": "سارا", "sarah": "سارا", "sepideh": "سپیده",
    "setareh": "ستاره", "shabnam": "شبنم", "shadi": "شادی", "shahrzad": "شهرزاد", "shaghayegh": "شقایق", "shiva": "شیوا",
    "shirin": "شیرین", "simin": "سیمین", "soheila": "سهیلا", "solmaz": "سولماز", "somayeh": "سمیه", "sogand": "سوگند",
    "soudabeh": "سودابه", "tahereh": "طاهره", "tara": "تارا", "termeh": "ترمه", "yalda": "یلدا", "yasaman": "یاسمن",
    "yasamin": "یاسمین", "zahra": "زهرا", "zeinab": "زینب", "ziba": "زیبا", "zohreh": "زهره",
    "mobina": "مبینا", "mojgan": "مژگان", "saba": "صبا", "roozbeh": "روزبه", "rouzbeh": "روزبه", "bita": "بیتا",
    "jamshid": "جمشید", "ahmadreza": "احمدرضا", "kimia": "کیمیا", "ilia": "ایلیا", "ilya": "ایلیا", "yeganeh": "یگانه",
    "aida": "آیدا", "ayda": "آیدا", "delaram": "دلارام", "donya": "دنیا", "fariba": "فریبا", "kiana": "کیانا",
    "ladan": "لادن", "mahshid": "مهشید", "melika": "ملیکا", "mehrnaz": "مهرناز", "nastaran": "نسترن", "sadaf": "صدف",
    "sanam": "صنم", "tina": "تینا", "kasra": "کسری", "kamyar": "کامیار", "khashayar": "خشایار", "mahan": "ماهان",
    "pejman": "پژمان", "sadegh": "صادق", "salman": "سلمان", "shervin": "شروین", "sohrab": "سهراب", "arshia": "عرشیا",
    "bardia": "بردیا", "aram": "آرام", "foad": "فواد", "iraj": "ایرج", "mamad": "ممد", "mobin": "مبین", "rasoul": "رسول",
    "rasool": "رسول", "sobhan": "سبحان", "yahya": "یحیی", "parvin": "پروین", "tannaz": "طناز", "avin": "آوین",
    "baran": "باران", "elmira": "المیرا", "kosar": "کوثر", "kowsar": "کوثر", "mahdis": "مهدیس", "paria": "پریا", "mary": "مری", "maryam": "مریم",
    "roza": "رزا", "sahra": "صحرا", "tiam": "تیام", "jamil": "جمیل", "ehsaan": "احسان", "mehrab": "مهراب",
}  # fmt: skip
