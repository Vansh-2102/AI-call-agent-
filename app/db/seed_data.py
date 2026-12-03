"""Idempotent database initializer and seeder: 30 Indian student records + 15 bilingual FAQs."""

import asyncio
from typing import Optional

from app.config import settings
from app.db.database import get_db, init_db
from app.db.models import hash_dob


# 30 realistic Indian student records:
# (student_id, name, phone_number, dob, hostel_block, room_number, pending_fee, mess_due, late_fee, due_date, preferred_language)
RAW_STUDENTS: list[tuple[str, str, str, str, str, str, float, float, float, str, str]] = [
    ("STU-1001", "Aarav Sharma", "+919876543201", "2004-03-14", "Aryabhatta Block", "A-101", 18500.0, 4200.0, 500.0, "2026-12-10", "hi"),
    ("STU-1002", "Priya Nair", "+919876543202", "2003-11-22", "Gargi Bhawan", "G-204", 12000.0, 3500.0, 0.0, "2026-12-15", "en"),
    ("STU-1003", "Rohan Deshmukh", "+919876543203", "2004-07-08", "Bhaskara Block", "B-312", 22000.0, 4800.0, 1000.0, "2026-12-05", "hi"),
    ("STU-1004", "Ananya Iyer", "+919876543204", "2005-01-19", "Sarojini Bhawan", "S-118", 0.0, 0.0, 0.0, "2026-12-20", "en"),
    ("STU-1005", "Vikramaditya Singh", "+919876543205", "2003-09-30", "Chanakya Block", "C-405", 15500.0, 3900.0, 250.0, "2026-12-12", "hi"),
    ("STU-1006", "Sneha Kulkarni", "+919876543206", "2004-05-11", "Gargi Bhawan", "G-109", 9500.0, 2800.0, 0.0, "2026-12-18", "en"),
    ("STU-1007", "Kabir Mehta", "+919876543207", "2004-12-03", "Tagore Block", "T-215", 24000.0, 5100.0, 1500.0, "2026-12-01", "hi"),
    ("STU-1008", "Ishita Chatterjee", "+919876543208", "2005-02-27", "Sarojini Bhawan", "S-302", 14000.0, 3200.0, 0.0, "2026-12-15", "en"),
    ("STU-1009", "Arjun Reddy", "+919876543209", "2003-06-15", "Aryabhatta Block", "A-208", 16000.0, 4000.0, 500.0, "2026-12-08", "en"),
    ("STU-1010", "Diya Joshi", "+919876543210", "2004-08-24", "Gargi Bhawan", "G-401", 0.0, 2100.0, 0.0, "2026-12-20", "hi"),
    ("STU-1011", "Siddharth Verma", "+919876543211", "2004-04-02", "Bhaskara Block", "B-104", 19500.0, 4500.0, 750.0, "2026-12-07", "hi"),
    ("STU-1012", "Meera Krishnan", "+919876543212", "2003-10-17", "Sarojini Bhawan", "S-220", 11000.0, 3000.0, 0.0, "2026-12-16", "en"),
    ("STU-1013", "Aditya Tiwari", "+919876543213", "2004-01-29", "Chanakya Block", "C-112", 21000.0, 4600.0, 1000.0, "2026-12-04", "hi"),
    ("STU-1014", "Kavya Menon", "+919876543214", "2005-03-06", "Gargi Bhawan", "G-315", 8000.0, 2500.0, 0.0, "2026-12-19", "en"),
    ("STU-1015", "Pranav Gupta", "+919876543215", "2003-12-21", "Tagore Block", "T-108", 17500.0, 3800.0, 500.0, "2026-12-09", "hi"),
    ("STU-1016", "Riya Kapoor", "+919876543216", "2004-09-12", "Sarojini Bhawan", "S-410", 0.0, 0.0, 0.0, "2026-12-22", "en"),
    ("STU-1017", "Harshvardhan Patel", "+919876543217", "2003-08-05", "Aryabhatta Block", "A-319", 23500.0, 4900.0, 1250.0, "2026-12-03", "hi"),
    ("STU-1018", "Nandini Rao", "+919876543218", "2004-06-28", "Gargi Bhawan", "G-112", 13500.0, 3400.0, 0.0, "2026-12-14", "en"),
    ("STU-1019", "Yashwant Chauhan", "+919876543219", "2004-02-14", "Bhaskara Block", "B-221", 15000.0, 3700.0, 250.0, "2026-12-11", "hi"),
    ("STU-1020", "Tanvi Bansal", "+919876543220", "2005-04-20", "Sarojini Bhawan", "S-105", 10500.0, 2900.0, 0.0, "2026-12-17", "hi"),
    ("STU-1021", "Devansh Malhotra", "+919876543221", "2003-07-13", "Chanakya Block", "C-308", 20000.0, 4300.0, 750.0, "2026-12-06", "en"),
    ("STU-1022", "Shruti Mishra", "+919876543222", "2004-10-09", "Gargi Bhawan", "G-218", 12500.0, 3100.0, 0.0, "2026-12-15", "hi"),
    ("STU-1023", "Nikhil Choudhary", "+919876543223", "2003-05-25", "Tagore Block", "T-402", 25000.0, 5200.0, 1500.0, "2026-12-02", "hi"),
    ("STU-1024", "Pooja Hegde", "+919876543224", "2004-11-30", "Sarojini Bhawan", "S-314", 0.0, 1800.0, 0.0, "2026-12-21", "en"),
    ("STU-1025", "Karanveer Gill", "+919876543225", "2004-01-07", "Aryabhatta Block", "A-410", 16500.0, 4100.0, 500.0, "2026-12-10", "hi"),
    ("STU-1026", "Aditi Saxena", "+919876543226", "2005-05-18", "Gargi Bhawan", "G-306", 11500.0, 3300.0, 0.0, "2026-12-16", "en"),
    ("STU-1027", "Manish Yadav", "+919876543227", "2003-04-16", "Bhaskara Block", "B-409", 18000.0, 4400.0, 500.0, "2026-12-08", "hi"),
    ("STU-1028", "Swati Sengupta", "+919876543228", "2004-07-23", "Sarojini Bhawan", "S-207", 9000.0, 2600.0, 0.0, "2026-12-18", "en"),
    ("STU-1029", "Rahul Bhardwaj", "+919876543229", "2003-09-04", "Chanakya Block", "C-203", 21500.0, 4700.0, 1000.0, "2026-12-05", "hi"),
    ("STU-1030", "Neha Agarwal", "+919876543230", "2004-12-12", "Tagore Block", "T-311", 13000.0, 3600.0, 0.0, "2026-12-14", "en"),
]


# 15 comprehensive bilingual (English & Hindi) hostel FAQs
BILINGUAL_FAQS: list[dict[str, str]] = [
    {
        "category": "payment_methods",
        "question_en": "How can I pay my hostel and mess fees online?",
        "answer_en": "You can pay online via the Student Hostel Portal using UPI, Debit/Credit Card, or Net Banking. Payments reflect immediately and generate a digital receipt.",
        "question_hi": "मैं अपनी हॉस्टल और मेस फीस ऑनलाइन कैसे जमा कर सकता हूँ?",
        "answer_hi": "आप स्टूडेंट हॉस्टल पोर्टल के माध्यम से UPI, डेबिट/क्रेडिट कार्ड या नेट बैंकिंग से ऑनलाइन भुगतान कर सकते हैं। भुगतान तुरंत अपडेट हो जाता है और डिजिटल रसीद मिल जाती है।",
        "keywords": "pay,payment,online,upi,card,netbanking,portal,fee,bhugtan,jama,kaise",
    },
    {
        "category": "payment_methods",
        "question_en": "Can I pay hostel fees via NEFT, RTGS, or Demand Draft at the office?",
        "answer_en": "Yes, NEFT/RTGS transfers to the Hostel Trust Account and Demand Drafts at the Hostel Accounts Counter (10 AM to 4 PM, Monday to Friday) are accepted.",
        "question_hi": "क्या मैं NEFT, RTGS या डिमांड ड्राफ्ट से ऑफिस में फीस जमा कर सकता हूँ?",
        "answer_hi": "हाँ, हॉस्टल ट्रस्ट अकाउंट में NEFT/RTGS या सोमवार से शुक्रवार सुबह 10 से शाम 4 बजे तक हॉस्टल अकाउंट्स काउंटर पर डिमांड ड्राफ्ट स्वीकार किए जाते हैं।",
        "keywords": "neft,rtgs,demand draft,dd,cash,office,counter,bank,transfer",
    },
    {
        "category": "payment_methods",
        "question_en": "Are installment plans available for pending hostel fees?",
        "answer_en": "Yes, students facing financial hardship can request a two-installment plan by submitting an application to the Chief Warden at least 5 days before the due date.",
        "question_hi": "क्या बकाया हॉस्टल फीस के लिए किश्तों (installment) की सुविधा उपलब्ध है?",
        "answer_hi": "हाँ, आर्थिक कठिनाई वाले छात्र देय तिथि से कम से कम 5 दिन पहले चीफ वार्डन को आवेदन देकर दो किश्तों में भुगतान की अनुमति ले सकते हैं।",
        "keywords": "installment,emi,parts,split,kisht,two parts,financial",
    },
    {
        "category": "payment_methods",
        "question_en": "Where can I download my fee payment receipt?",
        "answer_en": "Fee receipts are available under the 'Payment History' tab in the Student Hostel Portal within 15 minutes of a successful transaction.",
        "question_hi": "मैं अपनी फीस भुगतान की रसीद कहाँ से डाउनलोड कर सकता हूँ?",
        "answer_hi": "सफल भुगतान के 15 मिनट के भीतर स्टूडेंट हॉस्टल पोर्टल के 'Payment History' टैब से रसीद डाउनलोड की जा सकती है।",
        "keywords": "receipt,download,proof,slip,raseed,invoice,history",
    },
    {
        "category": "late_fee",
        "question_en": "What is the late fee penalty after the due date?",
        "answer_en": "A grace period of 3 days is provided. After that, a late fee of 100 rupees per day applies, capped at 1500 rupees per month.",
        "question_hi": "देय तिथि के बाद लेट फीस जुर्माना कितना लगता है?",
        "answer_hi": "देय तिथि के बाद 3 दिन की ग्रेस अवधि दी जाती है। उसके बाद 100 रुपये प्रतिदिन लेट फीस लगती है, जो प्रति माह अधिकतम 1500 रुपये तक होती है।",
        "keywords": "late fee,penalty,fine,grace,overdue,jurmana,due date",
    },
    {
        "category": "late_fee",
        "question_en": "Can a late fee penalty be waived?",
        "answer_en": "Late fee waivers are only granted for documented medical emergencies or scholarship disbursement delays, subject to Warden approval.",
        "question_hi": "क्या लेट फीस जुर्माना माफ किया जा सकता है?",
        "answer_hi": "लेट फीस माफी केवल मेडिकल इमरजेंसी या स्कॉलरशिप में देरी के प्रमाण पत्र के साथ वार्डन की स्वीकृति पर ही मिल सकती है।",
        "keywords": "waive,waiver,maaf,discount,reduce,medical,scholarship",
    },
    {
        "category": "late_fee",
        "question_en": "What happens if hostel fees remain unpaid for over 30 days?",
        "answer_en": "If dues remain unpaid beyond 30 days without an approved extension, mess access may be temporarily suspended and a notice is sent to the parents.",
        "question_hi": "यदि 30 दिनों से अधिक समय तक हॉस्टल फीस जमा न हो तो क्या होगा?",
        "answer_hi": "बिना अनुमति के 30 दिनों से अधिक बकाया रहने पर मेस सुविधा अस्थायी रूप से रोकी जा सकती है और अभिभावकों को सूचना भेजी जाती है।",
        "keywords": "unpaid,30 days,suspend,notice,parents,block,action",
    },
    {
        "category": "mess_dues",
        "question_en": "Are mess dues included in the hostel fee or billed separately?",
        "answer_en": "Mess dues are billed monthly based on actual dining days and shown separately from the semester hostel room rent, though both can be paid together on the portal.",
        "question_hi": "क्या मेस बिल हॉस्टल फीस में शामिल होता है या अलग से आता है?",
        "answer_hi": "मेस बिल हर महीने भोजन के दिनों के आधार पर अलग से बनता है, लेकिन आप पोर्टल पर हॉस्टल रेंट और मेस बिल दोनों एक साथ जमा कर सकते हैं।",
        "keywords": "mess,food,dining,bill,separate,included,khana",
    },
    {
        "category": "mess_dues",
        "question_en": "How do I apply for a mess rebate when going on leave?",
        "answer_en": "Submit an online mess leave form at least 48 hours before departure for absences of 4 or more consecutive days to receive a daily mess rebate.",
        "question_hi": "छुट्टी पर जाने पर मेस रिबेट (छूट) के लिए आवेदन कैसे करें?",
        "answer_hi": "लगातार 4 या अधिक दिनों की छुट्टी के लिए जाने से कम से कम 48 घंटे पहले ऑनलाइन मेस लीव फॉर्म भरें ताकि प्रतिदिन की मेस छूट मिल सके।",
        "keywords": "rebate,leave,vacation,holiday,mess off,deduction,chutti",
    },
    {
        "category": "mess_dues",
        "question_en": "What are the daily hostel mess timings?",
        "answer_en": "Breakfast is served from 7:30 AM to 9:30 AM, Lunch from 12:30 PM to 2:30 PM, Evening Snacks from 5:00 PM to 6:00 PM, and Dinner from 7:30 PM to 9:30 PM.",
        "question_hi": "हॉस्टल मेस में खाने का समय क्या है?",
        "answer_hi": "नाश्ता सुबह 7:30 से 9:30, दोपहर का खाना 12:30 से 2:30, शाम का नाश्ता 5:00 से 6:00 और रात का खाना 7:30 से 9:30 बजे तक मिलता है।",
        "keywords": "mess timing,breakfast,lunch,dinner,snacks,khane ka samay",
    },
    {
        "category": "hostel_timings",
        "question_en": "What is the hostel main gate curfew timing?",
        "answer_en": "The hostel main gate closes at 10:30 PM for all residents, and biometric attendance is mandatory between 9:30 PM and 10:30 PM.",
        "question_hi": "हॉस्टल के मुख्य गेट बंद होने का समय क्या है?",
        "answer_hi": "सभी छात्रों के लिए हॉस्टल का मुख्य गेट रात 10:30 बजे बंद होता है, और रात 9:30 से 10:30 बजे के बीच बायोमेट्रिक हाजिरी अनिवार्य है।",
        "keywords": "curfew,gate,timing,close,biometric,attendance,night,entry,samay",
    },
    {
        "category": "hostel_timings",
        "question_en": "How do I request permission for late entry or overnight leave?",
        "answer_en": "Apply for a Gate Pass through the Hostel App with parent/guardian approval at least 6 hours in advance for overnight leave or late entry after 10:30 PM.",
        "question_hi": "देर से आने या रात बाहर रुकने की अनुमति कैसे लें?",
        "answer_hi": "रात 10:30 बजे के बाद प्रवेश या नाइट आउट के लिए कम से कम 6 घंटे पहले हॉस्टल ऐप पर माता-पिता की स्वीकृति के साथ गेट पास के लिए आवेदन करें।",
        "keywords": "late entry,overnight,gate pass,night out,permission,anumati",
    },
    {
        "category": "hostel_timings",
        "question_en": "What are the visitor and parent visiting hours?",
        "answer_en": "Visitors and parents may meet residents in the Hostel Visitor Lounge between 9:00 AM and 7:00 PM after registering at the security desk. Visitors are not allowed inside residential rooms.",
        "question_hi": "हॉस्टल में माता-पिता या मेहमानों के मिलने का समय क्या है?",
        "answer_hi": "माता-पिता और मेहमान सुरक्षा डेस्क पर रजिस्टर करके सुबह 9:00 से शाम 7:00 बजे तक विजिटर लाउंज में मिल सकते हैं। कमरों के अंदर जाने की अनुमति नहीं है।",
        "keywords": "visitor,parents,guest,meet,lounge,visiting hours,milna",
    },
    {
        "category": "general",
        "question_en": "How do I report a room maintenance or Wi-Fi issue?",
        "answer_en": "Log a maintenance ticket in the Hostel Portal under 'Room Support' or inform your block caretaker. Electrical and plumbing issues are resolved within 24 hours.",
        "question_hi": "कमरे की मरम्मत या वाई-फाई की समस्या की शिकायत कहाँ करें?",
        "answer_hi": "हॉस्टल पोर्टल के 'Room Support' सेक्शन में टिकट दर्ज करें या अपने ब्लॉक केयरटेकर को बताएं। बिजली और पानी की समस्याएं 24 घंटे में ठीक कर दी जाती हैं।",
        "keywords": "maintenance,wifi,repair,electricity,plumbing,room,complaint,shikayat",
    },
    {
        "category": "general",
        "question_en": "How can I contact the Hostel Warden or Accounts Office?",
        "answer_en": "The Hostel Accounts Office is open Monday to Friday, 10:00 AM to 5:00 PM. For urgent matters, you can request a human callback through this helpline.",
        "question_hi": "मैं हॉस्टल वार्डन या अकाउंट्स ऑफिस से संपर्क कैसे कर सकता हूँ?",
        "answer_hi": "हॉस्टल अकाउंट्स ऑफिस सोमवार से शुक्रवार सुबह 10:00 से शाम 5:00 बजे तक खुला रहता है। किसी भी जरूरी सहायता के लिए आप इसी हेल्पलाइन पर कॉलबैक का अनुरोध कर सकते हैं।",
        "keywords": "warden,contact,accounts office,helpline,callback,phone,sampark",
    },
]


async def seed_database(db_path: Optional[str] = None) -> tuple[int, int]:
    """
    Initialize schema (WAL mode) and idempotently seed 30 students and 15 bilingual FAQs.
    Returns (total_students, total_faqs).
    """
    await init_db(db_path=db_path)

    async with get_db(db_path=db_path) as db:
        for (
            student_id,
            name,
            phone_number,
            dob,
            hostel_block,
            room_number,
            pending_fee,
            mess_due,
            late_fee,
            due_date,
            preferred_language,
        ) in RAW_STUDENTS:
            dob_hash = hash_dob(dob, settings.DOB_HASH_SALT)
            await db.execute(
                """
                INSERT OR IGNORE INTO students (
                    student_id, name, phone_number, dob_hash, hostel_block,
                    room_number, pending_fee, mess_due, late_fee, due_date, preferred_language
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    student_id,
                    name,
                    phone_number,
                    dob_hash,
                    hostel_block,
                    room_number,
                    pending_fee,
                    mess_due,
                    late_fee,
                    due_date,
                    preferred_language,
                ),
            )

        for faq in BILINGUAL_FAQS:
            cur = await db.execute(
                "SELECT 1 FROM faqs WHERE question_en = ? LIMIT 1;",
                (faq["question_en"],),
            )
            exists = await cur.fetchone()
            if not exists:
                await db.execute(
                    """
                    INSERT INTO faqs (
                        category, question_en, answer_en, question_hi, answer_hi, keywords
                    ) VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (
                        faq["category"],
                        faq["question_en"],
                        faq["answer_en"],
                        faq["question_hi"],
                        faq["answer_hi"],
                        faq["keywords"],
                    ),
                )

        await db.commit()

        s_cur = await db.execute("SELECT COUNT(*) AS cnt FROM students;")
        s_row = await s_cur.fetchone()
        f_cur = await db.execute("SELECT COUNT(*) AS cnt FROM faqs;")
        f_row = await f_cur.fetchone()

        return int(s_row["cnt"]), int(f_row["cnt"])


if __name__ == "__main__":
    students_count, faqs_count = asyncio.run(seed_database())
    print(
        f"Database '{settings.DATABASE_PATH}' initialized (WAL mode) and seeded idempotently: "
        f"{students_count} students, {faqs_count} bilingual FAQs."
    )
