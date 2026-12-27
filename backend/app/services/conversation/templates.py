"""Deterministic multilingual response templates (Phase 3.3).

Supported languages: English (``en``), Hindi (``hi``), Hinglish (``hinglish``),
and Tamil (``ta``).

Important honest disclosure:
    Tamil response templates are provided for polite handoff, clarification, and
    STOP acknowledgement. However, Tamil *input comprehension* remains
    conservatively fail-closed in Phase 2.3/3.2 (``AMBIGUOUS``), so uncertain
    Tamil messages escalate safely to human review rather than claiming full
    automated Tamil recovery support.

Safety rules:
    - Never promise refunds, discounts, compensation, free delivery, or exact
      courier arrival times.
    - Never claim a TMS action succeeded until verified by the backend.
    - Reuse ``build_opt_out_confirmation_text()`` from Phase 2.5 for STOP replies.
"""

from __future__ import annotations

from app.models.enums import TmsOptOutStatus
from app.services.suppression.service import build_opt_out_confirmation_text

_TEMPLATES: dict[str, dict[str, str]] = {
    "greeting": {
        "en": (
            "Hi! Sorry we missed you on your recent delivery attempt.\n"
            "How would you like to proceed? Tap an option below or reply directly:\n"
            "• Reschedule delivery (next 3 days, Mon–Sat)\n"
            "• Update address\n"
            "• Switch COD to prepaid link\n"
            "• Talk to a human agent"
        ),
        "hi": (
            "नमस्ते! आपकी हाल की डिलीवरी पूरी नहीं हो सकी — असुविधा के लिए खेद है।\n"
            "आप नीचे दिए विकल्प चुन सकते हैं या सीधे लिख सकते हैं:\n"
            "• डिलीवरी रीशेड्यूल करें (अगले 3 दिन, रविवार छोड़कर)\n"
            "• पता अपडेट करें\n"
            "• ऑनलाइन भुगतान (प्रीपेड लिंक)\n"
            "• ह्यूमन एजेंट से बात करें"
        ),
        "hinglish": (
            "Namaste! Aapki recent delivery miss ho gayi — sorry for the inconvenience.\n"
            "Aap niche buttons tap kar sakte hain ya seedha likh sakte hain:\n"
            "• Delivery reschedule karein (agle 3 din, Sunday chhod kar)\n"
            "• Address update karein\n"
            "• Online payment link (Prepaid)\n"
            "• Human agent se baat karein"
        ),
        "ta": (
            "வணக்கம்! உங்கள் சமீபத்திய டெலிவரியை முடிக்க முடியவில்லை. "
            "தொடர்ந்து உதவ எங்கள் குழுவிற்கு அனுப்புகிறோம் அல்லது உங்கள் விருப்பத்தை ஆங்கிலத்தில் பகிரலாம்."
        ),
    },
    "clarify_generic": {
        "en": (
            "I didn't quite catch that — happy to help! Would you like to reschedule delivery, "
            "update your address, get a prepaid payment link, check your product details, or talk to a human?"
        ),
        "hi": (
            "माफ़ कीजिए, मैं पूरी तरह समझ नहीं पाया। क्या आप डिलीवरी रीशेड्यूल करना, पता अपडेट करना, "
            "प्रीपेड लिंक लेना, प्रोडक्ट विवरण देखना या किसी एजेंट से बात करना चाहते हैं?"
        ),
        "hinglish": (
            "Sorry, main clearly samajh nahi paya! Kya aap delivery reschedule karna, address update karna, "
            "prepaid link lena, apna product check karna, ya human agent se baat karna chahte hain?"
        ),
        "ta": (
            "மன்னிக்கவும், உங்கள் கோரிக்கையை தெளிவாகப் புரிந்துகொள்ள முடியவில்லை. "
            "எங்கள் குழு உறுப்பினர் உங்களுக்கு உதவுவார்."
        ),
    },
    "ask_date_and_slot": {
        "en": (
            "Sure! Pick one of the next available delivery days below (Mon–Sat) and a time slot "
            "(Morning, Afternoon, or Evening) — or just type what works best for you."
        ),
        "hi": (
            "बिल्कुल! नीचे दिए गए अगले उपलब्ध दिनों (सोम–शनि) में से कोई तारीख और समय स्लॉट "
            "(Morning, Afternoon या Evening) चुनें या सीधे लिखें।"
        ),
        "hinglish": (
            "Bilkul! Niche diye gaye next available din (Mon–Sat) mein se date aur slot "
            "(Morning, Afternoon ya Evening) choose karein ya seedha reply karein."
        ),
        "ta": (
            "தயவுசெய்து உங்களுக்கு வசதியான டெலிவரி தேதி (ஞாயிறு தவிர) மற்றும் நேரத்தைத் தெரிவிக்கவும்."
        ),
    },
    "reattempt_sunday_rejected": {
        "en": (
            "Deliveries are not scheduled on Sunday. Please choose another date "
            "from today to 3 days ahead along with a slot (morning, afternoon, or evening)."
        ),
        "hi": (
            "रविवार को डिलीवरी शेड्यूल नहीं की जाती। कृपया आज से 3 दिन के भीतर कोई अन्य तारीख "
            "और स्लॉट (morning, afternoon या evening) चुनें।"
        ),
        "hinglish": (
            "Sunday ko delivery schedule nahi hoti. Please aaj se 3 din ke andar koi dusri date "
            "aur slot (morning, afternoon ya evening) choose karein."
        ),
        "ta": (
            "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. வேறு ஒரு தேதி மற்றும் நேரத்தைத் தேர்வு செய்யவும்."
        ),
    },
    "reattempt_invalid_window": {
        "en": (
            "That date or slot is not eligible. Please pick a date from today to 3 days ahead "
            "(excluding Sunday) and a slot: morning, afternoon, or evening."
        ),
        "hi": (
            "यह तारीख या स्लॉट मान्य नहीं है। कृपया आज से 3 दिन के भीतर (रविवार को छोड़कर) "
            "सही तारीख और morning, afternoon या evening स्लॉट बताएं।"
        ),
        "hinglish": (
            "Yeh date ya slot valid nahi hai. Please aaj se 3 din ke andar (Sunday chhod kar) "
            "date aur morning, afternoon ya evening slot bataiye."
        ),
        "ta": (
            "அந்தத் தேதி அல்லது நேரம் செல்லாது. தயவுசெய்து வேறு ஒரு தேதி மற்றும் நேரத்தை வழங்கவும்."
        ),
    },
    "ask_address_fields": {
        "en": (
            "To update your delivery address, please provide the missing details: {fields}. "
            "We need house/flat line, landmark, city, and a 6-digit pincode."
        ),
        "hi": (
            "पता अपडेट करने के लिए कृपया यह जानकारी दें: {fields}। "
            "हमें मकान/फ्लैट पता, लैंडमार्क, शहर और 6 अंकों का पिनकोड चाहिए।"
        ),
        "hinglish": (
            "Address update karne ke liye please yeh missing details dein: {fields}. "
            "Humein house/flat line, landmark, city aur 6-digit pincode chahiye."
        ),
        "ta": (
            "முகவரியைப் புதுப்பிக்க வீட்டு எண், அடையாளம், நகரம் மற்றும் 6 இலக்க அஞ்சல் குறியீட்டை வழங்கவும்."
        ),
    },
    "ask_address_fields_with_saved": {
        "en": (
            "Got it — I've saved: {saved}. To finish updating your delivery address, please share: {fields}."
        ),
        "hi": (
            "ठीक है — मैंने यह जानकारी सहेज ली है: {saved}। पता अपडेट पूरा करने के लिए कृपया यह दें: {fields}।"
        ),
        "hinglish": (
            "Noted — maine save kar liya hai: {saved}. Address update complete karne ke liye please yeh dein: {fields}."
        ),
        "ta": (
            "சேமிக்கப்பட்டது: {saved}. முகவரிப் புதுப்பிப்பை முடிக்க தேவையானவை: {fields}."
        ),
    },
    "ask_address_then_date_remaining": {
        "en": (
            "Happy to help with both! I've saved: {saved}. First, please share the remaining address detail(s): {fields}. "
            "Right after that, we'll schedule your delivery date and slot."
        ),
        "hi": (
            "दोनों में मदद करके खुशी होगी! मैंने यह जानकारी सहेज ली है: {saved}। पहले कृपया शेष पता विवरण दें: {fields}। "
            "इसके तुरंत बाद हम आपकी डिलीवरी तारीख और स्लॉट चुनेंगे।"
        ),
        "hinglish": (
            "Dono mein help kar deta hoon! Maine save kar liya hai: {saved}. Pehle baaki address detail(s) dein: {fields}. "
            "Uske turant baad hum delivery date aur slot select karenge."
        ),
        "ta": (
            "சேமிக்கப்பட்டது: {saved}. முதலில் மீதமுள்ள முகவரி விவரங்களை அனுப்பவும்: {fields}. "
            "அதன் பிறகு டெலிவரி தேதி மற்றும் நேரத்தைத் தேர்வு செய்யலாம்."
        ),
    },
    "pincode_list_unavailable": {
        "en": (
            "I can't show a full list of serviceable pincodes — I can only check one 6-digit pincode at a time. "
            "Please share another 6-digit pincode to check, or tap \"Talk to a human\" if you need help."
        ),
        "hi": (
            "मैं सेवा योग्य पिनकोड की पूरी सूची नहीं दिखा सकता — मैं एक बार में केवल एक 6 अंकों का पिनकोड जांच सकता हूँ। "
            "कृपया जांच के लिए कोई अन्य 6 अंकों का पिनकोड भेजें, या मदद के लिए \"Talk to a human\" चुनें।"
        ),
        "hinglish": (
            "Main serviceable pincodes ki puri list nahi dikha sakta — sirf ek 6-digit pincode ek baar check kar sakta hoon. "
            "Please koi dusra 6-digit pincode bhejiye, ya help ke liye \"Talk to a human\" tap karein."
        ),
        "ta": (
            "சேவை உள்ள அனைத்து அஞ்சல் குறியீடுகளின் பட்டியலையும் என்னால் காட்ட முடியாது — "
            "ஒரு நேரத்தில் ஒரு 6 இலக்க அஞ்சல் குறியீட்டை மட்டுமே சரிபார்க்க முடியும். "
            "வேறு 6 இலக்க அஞ்சல் குறியீட்டைப் பகிரவும் அல்லது எங்கள் குழுவைத் தொடர்புகொள்ளவும்."
        ),
    },
    "ask_address_clarify": {
        "en": (
            "We detected conflicting or unclear address details. Please send one complete address "
            "with house/flat number, landmark, city, and a 6-digit pincode."
        ),
        "hi": (
            "हमें अस्पष्ट या परस्पर विरोधी पता विवरण मिले हैं। कृपया एक पूरा पता भेजें "
            "जिसमें मकान/फ्लैट नंबर, लैंडमार्क, शहर और 6 अंकों का पिनकोड हो।"
        ),
        "hinglish": (
            "Humein conflicting ya unclear address details mile hain. Please ek complete address bhejein "
            "jisme house/flat number, landmark, city aur 6-digit pincode ho."
        ),
        "ta": (
            "முகவரி விவரங்கள் தெளிவாக இல்லை. முழு முகவரியை ஒரே செய்தியில் அனுப்பவும்."
        ),
    },
    "pincode_invalid": {
        "en": "Please provide a valid 6-digit pincode so we can check delivery serviceability.",
        "hi": "कृपया सही 6 अंकों का पिनकोड दें ताकि हम डिलीवरी उपलब्धता जांच सकें।",
        "hinglish": "Please ek valid 6-digit pincode dein taaki hum delivery serviceability check kar sakein.",
        "ta": "தயவுசெய்து சரியான 6 இலக்க அஞ்சல் குறியீட்டை வழங்கவும்.",
    },
    "pincode_unserviceable": {
        "en": "That pincode is currently not serviceable. Please share another serviceable 6-digit pincode or contact support.",
        "hi": "यह पिनकोड अभी सेवा योग्य नहीं है। कृपया कोई अन्य सेवा योग्य 6 अंकों का पिनकोड दें या सहायता टीम से संपर्क करें।",
        "hinglish": "Yeh pincode abhi serviceable nahi hai. Please koi dusra serviceable 6-digit pincode dein.",
        "ta": "இந்த அஞ்சல் குறியீட்டிற்கு தற்போது சேவை இல்லை. வேறு அஞ்சல் குறியீட்டை வழங்கவும்.",
    },
    "confirm_prepaid": {
        "en": "Please confirm if you would like to convert this COD order to prepaid so we can request a payment link.",
        "hi": "कृपया पुष्टि करें कि क्या आप इस COD ऑर्डर को प्रीपेड में बदलना चाहते हैं ताकि हम भुगतान लिंक का अनुरोध कर सकें।",
        "hinglish": "Please confirm karein ki kya aap is COD order ko prepaid mein convert karna chahte hain taaki hum payment link request kar sakein.",
        "ta": "இந்த ஆர்டரை prepaid ஆக மாற்ற விரும்புகிறீர்களா என்பதை உறுதிப்படுத்தவும்.",
    },
    "already_prepaid": {
        "en": "This order is already prepaid. Please let us know your preferred reattempt date and slot if needed.",
        "hi": "यह ऑर्डर पहले से प्रीपेड है। यदि आवश्यक हो तो कृपया पुनः डिलीवरी की तारीख और स्लॉट बताएं।",
        "hinglish": "Yeh order already prepaid hai. Agar chahiye to please reattempt date aur slot bataiye.",
        "ta": "இந்த ஆர்டர் ஏற்கனவே prepaid ஆகும். டெலிவரி தேதி மற்றும் நேரத்தைத் தெரிவிக்கவும்.",
    },
    "confirm_never_ordered_rto": {
        "en": "Please confirm that you did not place this order and would like us to mark it for Return to Origin (RTO).",
        "hi": "कृपया पुष्टि करें कि आपने यह ऑर्डर नहीं दिया था और इसे Return to Origin (RTO) करने के लिए सहमत हैं।",
        "hinglish": "Please confirm karein ki aapne yeh order place nahi kiya tha aur ise Return to Origin (RTO) mark karwana chahte hain.",
        "ta": "இந்த ஆர்டரை நீங்கள் இடவில்லை என்றால் RTO செய்ய உறுதிப்படுத்தவும்.",
    },
    "action_in_progress": {
        "en": "Your delivery update request is currently being processed. We will confirm once it is verified.",
        "hi": "आपका डिलीवरी अपडेट अनुरोध प्रक्रिया में है। सत्यापन होते ही हम आपको सूचित करेंगे।",
        "hinglish": "Aapka delivery update request abhi process ho raha hai. Verify hote hi hum confirm karenge.",
        "ta": "உங்கள் டெலிவரி புதுப்பிப்பு கோரிக்கை செயலாக்கப்படுகிறது. உறுதிப்படுத்தப்பட்டவுடன் தெரிவிப்போம்.",
    },
    "action_already_completed": {
        "en": (
            "Your previous delivery instruction has already been completed. "
            "No duplicate change was submitted. If you need a different valid delivery date and slot, please share them explicitly."
        ),
        "hi": (
            "आपका पिछला डिलीवरी निर्देश पहले ही पूरा हो चुका है। "
            "कोई डुप्लीकेट बदलाव नहीं भेजा गया। यदि आपको कोई नई मान्य तारीख और स्लॉट चाहिए, तो कृपया स्पष्ट रूप से बताएं।"
        ),
        "hinglish": (
            "Aapka pichhla delivery instruction pehle hi complete ho chuka hai. "
            "Koi duplicate update nahi bheja gaya. Agar aapko koi nayi valid date aur slot chahiye, to clearly bataiye."
        ),
        "ta": (
            "உங்கள் முந்தைய டெலிவரி வழிமுறை ஏற்கனவே நிறைவேற்றப்பட்டுள்ளது. "
            "நகல் மாற்றம் எதுவும் அனுப்பப்படவில்லை."
        ),
    },
    "action_already_completed_reattempt": {
        "en": (
            "Your delivery is already rescheduled for {date} ({slot}). "
            "No duplicate change was submitted. Want a different date or slot? Tap one of the options below or share it directly."
        ),
        "hi": (
            "आपकी डिलीवरी पहले ही {date} ({slot}) के लिए रीशेड्यूल हो चुकी है। "
            "कोई डुप्लीकेट बदलाव नहीं भेजा गया। यदि दूसरी तारीख या स्लॉट चाहिए तो नीचे चुनें या बताएं।"
        ),
        "hinglish": (
            "Aapki delivery pehle hi {date} ({slot}) ke liye schedule ho chuki hai. "
            "Koi duplicate update nahi bheja gaya. Alag date ya slot chahiye to niche se choose karein ya bataiye!"
        ),
        "ta": (
            "உங்கள் டெலிவரி ஏற்கனவே {date} ({slot}) அன்று திட்டமிடப்பட்டுள்ளது. நகல் மாற்றம் எதுவும் அனுப்பப்படவில்லை."
        ),
    },
    "action_already_completed_other_request": {
        "en": (
            "Your delivery is already rescheduled for {date} ({slot}), so I didn't overwrite it automatically. "
            "To also request an address update or online payment link, please tap \"Talk to a human\" and our team will help right away."
        ),
        "hi": (
            "आपकी डिलीवरी पहले ही {date} ({slot}) के लिए रीशेड्यूल है, इसलिए मैंने इसे स्वतः बदला नहीं। "
            "यदि आप पता अपडेट या ऑनलाइन भुगतान लिंक भी चाहते हैं, तो \"Talk to a human\" चुनें — हमारी टीम तुरंत मदद करेगी।"
        ),
        "hinglish": (
            "Aapki delivery pehle hi {date} ({slot}) ke liye scheduled hai, isliye maine ise overwrite nahi kiya. "
            "Agar aapko address update ya payment link bhi chahiye, to \"Talk to a human\" tap karein — humari team turant help karegi."
        ),
        "ta": (
            "உங்கள் டெலிவரி ஏற்கனவே {date} ({slot}) அன்று திட்டமிடப்பட்டுள்ளது. முகவரி அல்லது கட்டண மாற்றத்திற்கு எங்கள் குழு உதவும்."
        ),
    },
    "ask_address_then_date": {
        "en": (
            "Happy to help with both! First, please send your updated address in one message "
            "(house/flat line, landmark, city, and 6-digit pincode). Once that's ready, we'll pick your delivery date and slot."
        ),
        "hi": (
            "दोनों में मदद करके खुशी होगी! पहले कृपया अपना नया पता एक ही संदेश में भेजें "
            "(मकान/फ्लैट पता, लैंडमार्क, शहर और 6 अंकों का पिनकोड)। उसके बाद हम आपकी तारीख और स्लॉट चुनेंगे।"
        ),
        "hinglish": (
            "Dono mein help kar deta hoon! Pehle apna updated address ek message mein bhejiye "
            "(house/flat line, landmark, city aur 6-digit pincode). Uske baad hum delivery date aur slot select karenge."
        ),
        "ta": (
            "முதலில் உங்கள் முழு புதிய முகவரியை (வீட்டு எண், அடையாளம், நகரம், 6 இலக்க அஞ்சல் குறியீடு) அனுப்பவும். "
            "அதன் பிறகு டெலிவரி தேதி மற்றும் நேரத்தைத் தேர்வு செய்யலாம்."
        ),
    },
    "low_conf_handoff": {
        "en": (
            "Sorry, I'm still having trouble understanding that request. "
            "I've paused automated replies and passed this chat to our operations team so a human specialist can help you directly."
        ),
        "hi": (
            "क्षमा करें, मैं इस अनुरोध को अभी भी ठीक से समझ नहीं पाया। "
            "मैंने स्वचालित उत्तर रोक दिए हैं और यह चैट हमारी संचालन टीम को भेज दी है ताकि कोई सदस्य सीधे आपकी मदद कर सके।"
        ),
        "hinglish": (
            "Sorry, mujhe yeh message clearly samajh nahi aa raha. "
            "Maine automated replies rok diye hain aur yeh chat operations team ko de di hai taaki human specialist aapki direct help kare."
        ),
        "ta": (
            "மன்னிக்கவும், உங்கள் கோரிக்கையைப் புரிந்துகொள்ள முடியவில்லை. "
            "மேலும் உதவிக்கு எங்கள் செயல்பாட்டுக் குழுவிற்கு மாற்றியுள்ளேன்."
        ),
    },
    "confirm_reattempt": {
        "en": "Please confirm if you would like us to schedule a delivery reattempt for {date} ({slot}).",
        "hi": "कृपया पुष्टि करें कि क्या आप {date} ({slot}) को डिलीवरी पुनः प्रयास शेड्यूल करना चाहते हैं।",
        "hinglish": "Please confirm karein ki kya aap {date} ({slot}) ko delivery reattempt schedule karna chahte hain.",
        "ta": "{date} ({slot}) அன்று டெலிவரி மறுமுயற்சி திட்டமிடலாமா என்பதை உறுதிப்படுத்தவும்.",
    },
    "reattempt_verified": {
        "en": "Your delivery reattempt has been scheduled for {date} ({slot}).",
        "hi": "आपकी डिलीवरी पुनः प्रयास के लिए {date} ({slot}) को शेड्यूल कर दी गई है।",
        "hinglish": "Aapka delivery reattempt {date} ({slot}) ke liye schedule ho gaya hai.",
        "ta": "உங்கள் டெலிவரி மறுமுயற்சி {date} ({slot}) அன்று திட்டமிடப்பட்டுள்ளது.",
    },
    "address_verified": {
        "en": "Your updated delivery address has been verified and saved in the delivery system.",
        "hi": "आपका अपडेट किया गया डिलीवरी पता सत्यापित होकर डिलीवरी सिस्टम में सहेज लिया गया है।",
        "hinglish": "Aapka updated delivery address verify hokar delivery system mein save ho gaya hai.",
        "ta": "உங்கள் புதுப்பிக்கப்பட்ட முகவரி டெலிவரி அமைப்பில் சேமிக்கப்பட்டுள்ளது.",
    },
    "prepaid_verified": {
        "en": "Your order has been converted to prepaid. Here is your payment link: {payment_link}",
        "hi": "आपका ऑर्डर प्रीपेड में बदल दिया गया है। आपका भुगतान लिंक: {payment_link}",
        "hinglish": "Aapka order prepaid mein convert ho gaya hai. Aapka payment link: {payment_link}",
        "ta": "உங்கள் ஆர்டர் prepaid ஆக மாற்றப்பட்டது. கட்டண இணைப்பு: {payment_link}",
    },
    "prepaid_verified_no_link": {
        "en": "Your order has been converted to prepaid in the delivery system.",
        "hi": "आपका ऑर्डर डिलीवरी सिस्टम में प्रीपेड में बदल दिया गया है।",
        "hinglish": "Aapka order delivery system mein prepaid mein convert ho gaya hai.",
        "ta": "உங்கள் ஆர்டர் டெலிவரி அமைப்பில் prepaid ஆக மாற்றப்பட்டது.",
    },
    "prepaid_link_pending": {
        "en": "Your payment link has been generated. Payment is still pending. Please complete the payment using the link: {payment_link}",
        "hi": "आपका भुगतान लिंक बन गया है। भुगतान अभी लंबित है। कृपया इस लिंक से भुगतान पूरा करें: {payment_link}",
        "hinglish": "Aapka payment link generate ho gaya hai. Payment abhi pending hai. Please is link se payment complete karein: {payment_link}",
        "ta": "உங்கள் கட்டண இணைப்பு உருவாக்கப்பட்டுள்ளது. கட்டணம் இன்னும் நிலுவையில் உள்ளது. தயவுசெய்து இந்த இணைப்பு மூலம் கட்டணத்தை செலுத்தவும்: {payment_link}",
    },
    "prepaid_pending_no_link": {
        "en": "Your prepaid payment request has been recorded. Payment is still pending. Please wait for a verified payment link or contact our operations team.",
        "hi": "आपका प्रीपेड भुगतान अनुरोध दर्ज हो गया है। भुगतान अभी लंबित है। कृपया सत्यापित भुगतान लिंक की प्रतीक्षा करें या हमारी टीम से संपर्क करें।",
        "hinglish": "Aapka prepaid payment request record ho gaya hai. Payment abhi pending hai. Please verified payment link ka wait karein ya operations team se sampark karein.",
        "ta": "உங்கள் prepaid கட்டண கோரிக்கை பதிவு செய்யப்பட்டுள்ளது. கட்டணம் இன்னும் நிலுவையில் உள்ளது. சரிபார்க்கப்பட்ட கட்டண இணைப்பிற்காக காத்திருக்கவும் அல்லது எங்கள் குழுவைத் தொடர்புகொள்ளவும்.",
    },
    "rto_verified": {
        "en": "Your shipment has been marked for Return to Origin (RTO) as requested.",
        "hi": "आपके अनुरोध के अनुसार शिपमेंट को Return to Origin (RTO) चिह्नित कर दिया गया है।",
        "hinglish": "Aapke request ke mutabik shipment ko Return to Origin (RTO) mark kar diya gaya hai.",
        "ta": "உங்கள் கோரிக்கையின்படி ஆர்டர் RTO எனக் குறிக்கப்பட்டுள்ளது.",
    },
    "action_failed": {
        "en": "We could not complete that update automatically. Our operations team will review and assist you.",
        "hi": "हम यह अपडेट स्वतः पूरा नहीं कर सके। हमारी टीम इसकी समीक्षा कर आपकी सहायता करेगी।",
        "hinglish": "Hum yeh update automatically complete nahi kar sake. Humari operations team isse review karke help karegi.",
        "ta": "இந்தப் புதுப்பிப்பைத் தானாக முடிக்க முடியவில்லை. எங்கள் குழு உங்களுக்கு உதவும்.",
    },
    "no_promise_decline": {
        "en": (
            "I cannot promise refunds, discounts, compensation, or free delivery here. "
            "I can help reschedule delivery, update your address, switch to prepaid, or mark RTO."
        ),
        "hi": (
            "मैं यहाँ रिफंड, छूट, मुआवज़ा या मुफ़्त डिलीवरी का वादा नहीं कर सकता। "
            "मैं डिलीवरी पुनर्निर्धारित करने, पता बदलने, प्रीपेड करने या RTO में मदद कर सकता हूँ।"
        ),
        "hinglish": (
            "Main yahan refund, discount, compensation ya free delivery promise nahi kar sakta. "
            "Main delivery reschedule, address update, prepaid switch ya RTO mein help kar sakta hoon."
        ),
        "ta": (
            "தள்ளுபடி, பணத்தைத் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரியை நான் உறுதியளிக்க முடியாது. "
            "மறுமுயற்சி அல்லது முகவரி மாற்றத்திற்கு உதவ முடியும்."
        ),
    },
    "off_topic_redirect": {
        "en": (
            "I can only help with this delivery attempt. Please let me know if you want to "
            "reschedule, update your address, convert to prepaid, or cancel (RTO)."
        ),
        "hi": (
            "मैं केवल इस डिलीवरी से संबंधित सहायता कर सकता हूँ। कृपया बताएं कि आप "
            "पुनर्निर्धारण, पता अपडेट, प्रीपेड या RTO में से क्या चाहते हैं।"
        ),
        "hinglish": (
            "Main sirf is delivery ke baare mein help kar sakta hoon. Please bataiye aap "
            "reschedule, address update, prepaid ya RTO mein se kya chahte hain."
        ),
        "ta": (
            "இந்த டெலிவரி தொடர்பான உதவியை மட்டுமே என்னால் வழங்க முடியும்."
        ),
    },
    "close_politely_abuse": {
        "en": (
            "I am closing this automated chat to keep things respectful. "
            "Our operations team has been notified if you need further assistance."
        ),
        "hi": (
            "सम्मानजनक संवाद बनाए रखने के लिए मैं इस स्वचालित चैट को समाप्त कर रहा हूँ। "
            "आवश्यक सहायता के लिए हमारी संचालन टीम को सूचित कर दिया गया है।"
        ),
        "hinglish": (
            "Respectful conversation banaye rakhne ke liye main yeh automated chat close kar raha hoon. "
            "Further help ke liye humari operations team ko notify kar diya gaya hai."
        ),
        "ta": (
            "இந்தத் தானியங்கி உரையாடலை இத்துடன் முடித்துக்கொள்கிறேன். "
            "மேலும் உதவிக்கு எங்கள் செயல்பாட்டுக் குழுவிற்குத் தெரிவிக்கப்பட்டுள்ளது."
        ),
    },
    "reminder": {
        "en": (
            "Quick reminder: please share your preferred delivery date (today to 3 days ahead, excluding Sunday) "
            "and slot (morning, afternoon, or evening), or reply STOP to opt out."
        ),
        "hi": (
            "एक छोटा रिमाइंडर: कृपया अपनी पसंदीदा डिलीवरी तारीख (रविवार छोड़कर) और स्लॉट बताएं, "
            "या संदेश बंद करने के लिए STOP लिखें।"
        ),
        "hinglish": (
            "Ek quick reminder: please apni preferred delivery date (Sunday chhod kar) aur slot bataiye, "
            "ya messages band karne ke liye STOP reply karein."
        ),
        "ta": (
            "நினைவூட்டல்: உங்கள் விருப்பமான டெலிவரி தேதி மற்றும் நேரத்தைத் தெரிவிக்கவும்."
        ),
    },
    "human_handoff": {
        "en": "Of course — I've paused automated replies and handed this chat over to our operations team. A human specialist will pick it up shortly.",
        "hi": "बिल्कुल — मैंने स्वचालित उत्तर रोक दिए हैं और यह चैट हमारी संचालन टीम को सौंप दी है। एक टीम सदस्य जल्द ही आपसे जुड़ेगा।",
        "hinglish": "Bilkul — maine automated replies rok diye hain aur yeh chat humari operations team ko handover kar di hai. Jaldi hi team specialist help karega.",
        "ta": "உங்கள் கோரிக்கை எங்கள் செயல்பாட்டுக் குழுவிற்கு அனுப்பப்பட்டுள்ளது. விரைவில் உதவி கிடைக்கும்.",
    },
    "wrong_customer_handoff": {
        "en": (
            "Thank you for letting us know. I have paused automated updates and escalated this to our "
            "operations team for verification without sharing any order details."
        ),
        "hi": (
            "सूचित करने के लिए धन्यवाद। मैंने बिना किसी ऑर्डर जानकारी के स्वचालित अपडेट रोक दिए हैं "
            "और जांच के लिए हमारी टीम को भेज दिया है।"
        ),
        "hinglish": (
            "Batane ke liye thanks. Maine bina koi order details share kiye automated updates rok diye hain "
            "aur verification ke liye operations team ko escalate kar diya hai."
        ),
        "ta": (
            "தகவலுக்கு நன்றி. எந்த ஆர்டர் விவரமும் பகிராமல் எங்கள் குழுவின் ஆய்வுக்கு அனுப்பியுள்ளேன்."
        ),
    },
    "ambiguous_opt_out_clarify": {
        "en": (
            "To make sure we respect your preference, I have paused automated recovery messages "
            "and escalated this to our team. If you want no further messages, please reply STOP."
        ),
        "hi": (
            "आपकी पसंद का सम्मान करने के लिए मैंने स्वचालित संदेश रोक दिए हैं और टीम को सूचित कर दिया है। "
            "यदि आप आगे कोई संदेश नहीं चाहते तो कृपया STOP लिखें।"
        ),
        "hinglish": (
            "Aapki preference respect karne ke liye maine automated messages rok diye hain aur team ko escalate kar diya hai. "
            "Agar aapko aur messages nahi chahiye to please STOP reply karein."
        ),
        "ta": (
            "உங்கள் விருப்பத்தை உறுதிப்படுத்த தானியங்கி செய்திகளை நிறுத்தி எங்கள் குழுவிற்கு அனுப்பியுள்ளேன்."
        ),
    },
    "unsupported_language_handoff": {
        "en": (
            "I want to handle your message accurately, so I have paused automated replies and "
            "routed this conversation to our operations team."
        ),
        "hi": (
            "आपके संदेश को सही से समझने के लिए मैंने स्वचालित उत्तर रोक दिए हैं और "
            "इस बातचीत को हमारी संचालन टीम को सौंप दिया है।"
        ),
        "hinglish": (
            "Aapke message ko accurately handle karne ke liye maine automated replies rok diye hain "
            "aur yeh chat operations team ko route kar di hai."
        ),
        "ta": (
            "உங்கள் செய்தியைத் துல்லியமாகக் கையாள தானியங்கி பதில்களை நிறுத்தி எங்கள் குழுவிற்கு மாற்றியுள்ளேன்."
        ),
    },
    "shipment_question_info": {
        "en": (
            "I can help reschedule your delivery (today to 3 days ahead, excluding Sunday), "
            "update your address with a serviceable 6-digit pincode, convert COD to prepaid, or mark RTO."
        ),
        "hi": (
            "मैं डिलीवरी पुनर्निर्धारित करने, सेवा योग्य 6 अंकों के पिनकोड से पता अपडेट करने, "
            "COD को प्रीपेड में बदलने या RTO करने में मदद कर सकता हूँ।"
        ),
        "hinglish": (
            "Main delivery reschedule karne, serviceable 6-digit pincode ke saath address update karne, "
            "COD ko prepaid mein convert karne ya RTO mark karne mein help kar sakta hoon."
        ),
        "ta": (
            "மறுமுயற்சி திட்டமிடல், முகவரி புதுப்பிப்பு, prepaid மாற்றம் அல்லது RTO செய்ய உதவ முடியும்."
        ),
    },
    "ask_slot_only": {
        "en": "Great — I've noted {date}. Which delivery slot works best: Morning, Afternoon, or Evening?",
        "hi": "बढ़िया — तारीख {date} नोट कर ली है। कौन-सा स्लॉट सही रहेगा: Morning, Afternoon या Evening?",
        "hinglish": "Badhiya — {date} note kar li hai! Kaunsa slot best rahega: Morning, Afternoon ya Evening?",
        "ta": "சரி — தேதி {date} குறிக்கப்பட்டது. காலை, மதியம் அல்லது மாலை நேரத்தைத் தெரிவிக்கவும்.",
    },
    "ask_date_only": {
        "en": "Got it — {slot} slot noted! Tap or type your preferred delivery date below (next 3 days, Mon–Sat).",
        "hi": "ठीक है — {slot} स्लॉट नोट कर लिया! नीचे से अपनी पसंदीदा तारीख चुनें या लिखें (अगले 3 दिन, सोम–शनि)।",
        "hinglish": "Got it — {slot} slot note kar liya! Niche buttons se apni preferred date choose karein ya likhein (next 3 din, Mon–Sat).",
        "ta": "சரி — {slot} நேரம் குறிக்கப்பட்டது. ஞாயிறு தவிர்த்து விருப்பமான தேதியைத் தெரிவிக்கவும்.",
    },
    "reattempt_sunday_keep_slot": {
        "en": (
            "Deliveries are not scheduled on Sunday ({rejected_date}). "
            "I have kept your {slot} slot — please choose another date from today to 3 days ahead."
        ),
        "hi": (
            "रविवार ({rejected_date}) को डिलीवरी नहीं होती। "
            "मैंने आपका {slot} स्लॉट सेव रखा है — कृपया आज से 3 दिन के भीतर कोई अन्य तारीख चुनें।"
        ),
        "hinglish": (
            "Sunday ({rejected_date}) ko delivery nahi hoti. "
            "Maine aapka {slot} slot save rakha hai — please aaj se 3 din ke andar koi dusri date bataiye."
        ),
        "ta": (
            "ஞாயிற்றுக்கிழமை ({rejected_date}) டெலிவரி இல்லை. "
            "உங்கள் {slot} நேரம் சேமிக்கப்பட்டுள்ளது — வேறு தேதியைத் தெரிவிக்கவும்."
        ),
    },
    "reattempt_invalid_window_keep_slot": {
        "en": (
            "That date ({rejected_date}) is outside the allowed window (today to 3 days ahead, excluding Sunday). "
            "I have kept your {slot} slot — please share a valid date."
        ),
        "hi": (
            "यह तारीख ({rejected_date}) मान्य सीमा (आज से 3 दिन, रविवार छोड़कर) से बाहर है। "
            "मैंने आपका {slot} स्लॉट सेव रखा है — कृपया कोई सही तारीख बताएं।"
        ),
        "hinglish": (
            "Yeh date ({rejected_date}) valid window (aaj se 3 din, Sunday chhod kar) ke bahar hai. "
            "Maine aapka {slot} slot save rakha hai — please ek valid date bataiye."
        ),
        "ta": (
            "இந்தத் தேதி ({rejected_date}) செல்லுபடியாகாது. உங்கள் {slot} நேரம் சேமிக்கப்பட்டுள்ளது — சரியான தேதியைத் தெரிவிக்கவும்."
        ),
    },
    "reattempt_day_date_mismatch": {
        "en": (
            "{date} is actually a {actual_day}, not {stated_day}. "
            "Please confirm which date you would like for your delivery."
        ),
        "hi": (
            "{date} वास्तव में {actual_day} है, {stated_day} नहीं। "
            "कृपया पुष्टि करें कि आप किस तारीख को डिलीवरी चाहते हैं।"
        ),
        "hinglish": (
            "{date} actually {actual_day} hai, {stated_day} nahi. "
            "Please confirm karein ki aap kaunsi date par delivery chahte hain."
        ),
        "ta": (
            "{date} என்பது {actual_day}, {stated_day} அல்ல. எந்தத் தேதியில் டெலிவரி வேண்டும் என்பதை உறுதிப்படுத்தவும்."
        ),
    },
    "reattempt_date_ambiguous": {
        "en": (
            "I could not understand that date clearly. Please share a date from today to 3 days ahead "
            "(for example, '28 December' or 'tomorrow'), excluding Sunday."
        ),
        "hi": (
            "मैं वह तारीख स्पष्ट रूप से समझ नहीं सका। कृपया आज से 3 दिन के भीतर कोई तारीख बताएं "
            "(जैसे '28 December' या 'कल'), रविवार को छोड़कर।"
        ),
        "hinglish": (
            "Main woh date clearly samajh nahi paya. Please aaj se 3 din ke andar ek date bataiye "
            "(jaise '28 December' ya 'kal'), Sunday chhod kar."
        ),
        "ta": (
            "அந்தத் தேதியைப் புரிந்துகொள்ள முடியவில்லை. ஞாயிறு தவிர்த்து சரியான தேதியைத் தெரிவிக்கவும்."
        ),
    },
}


def render_template(
    template_key: str,
    language: str | None = "en",
    *,
    params: dict[str, str] | None = None,
    tms_opt_out_status: TmsOptOutStatus | None = None,
) -> str:
    """Render a safe deterministic multilingual template."""
    lang = (language or "en").strip().lower()
    if lang not in ("en", "hi", "hinglish", "ta"):
        lang = "en"

    if template_key == "opt_out_pending":
        return build_opt_out_confirmation_text(
            tms_opt_out_status or TmsOptOutStatus.PENDING,
            lang,
        )

    entry = _TEMPLATES.get(template_key)
    if entry is None:
        entry = _TEMPLATES["clarify_generic"]
    text = entry.get(lang) or entry["en"]
    if params:
        try:
            return text.format(**params)
        except (KeyError, ValueError):
            return text
    return text
