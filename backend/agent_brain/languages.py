"""Languages an agent can speak, and the fixed lines it says in each.

These lines are spoken word for word (never through the LLM), so the AI
disclosure and the recording notice are always said exactly.
"""
from __future__ import annotations

# Our language code -> BCP-47 locale the Sarvam speech services use.
LOCALES: dict[str, str] = {
    "hi": "hi-IN",
    "en": "en-IN",
    "te": "te-IN",
    "ta": "ta-IN",
    "kn": "kn-IN",
    "ml": "ml-IN",
    "mr": "mr-IN",
    "gu": "gu-IN",
    "bn": "bn-IN",
    "pa": "pa-IN",
    "od": "od-IN",
}

NAMES: dict[str, str] = {
    "hi": "Hindi", "en": "English", "te": "Telugu", "ta": "Tamil", "kn": "Kannada",
    "ml": "Malayalam", "mr": "Marathi", "gu": "Gujarati", "bn": "Bengali",
    "pa": "Punjabi", "od": "Odia",
}

# Opening line when the agent places the call.
OUTBOUND_OPENERS: dict[str, str] = {
    "hi": "नमस्ते, मैं {business} की ओर से AI सहायक बोल रही हूँ। क्या अभी दो मिनट बात हो सकती है?",
    "en": "Hello, this is an AI assistant calling from {business}. Is this a good time for two minutes?",
    "te": "నమస్కారం, నేను {business} తరఫున AI అసిస్టెంట్‌ని మాట్లాడుతున్నాను. ఇప్పుడు రెండు నిమిషాలు మాట్లాడవచ్చా?",
    "ta": "வணக்கம், நான் {business} சார்பாக பேசும் AI உதவியாளர். இப்போது இரண்டு நிமிடம் பேசலாமா?",
    "kn": "ನಮಸ್ಕಾರ, ನಾನು {business} ಪರವಾಗಿ ಮಾತನಾಡುತ್ತಿರುವ AI ಸಹಾಯಕಿ. ಈಗ ಎರಡು ನಿಮಿಷ ಮಾತನಾಡಬಹುದೇ?",
    "ml": "നമസ്കാരം, ഞാൻ {business}-ന്റെ AI സഹായിയാണ്. ഇപ്പോൾ രണ്ട് മിനിറ്റ് സംസാരിക്കാമോ?",
    "mr": "नमस्कार, मी {business} कडून बोलणारी AI सहाय्यक आहे. आता दोन मिनिटं बोलू शकतो का?",
    "gu": "નમસ્તે, હું {business} તરફથી AI સહાયક બોલું છું. શું અત્યારે બે મિનિટ વાત થઈ શકે?",
    "bn": "নমস্কার, আমি {business}-এর পক্ষ থেকে AI সহকারী বলছি। এখন কি দু মিনিট কথা বলা যাবে?",
    "pa": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ, ਮੈਂ {business} ਵੱਲੋਂ AI ਸਹਾਇਕ ਬੋਲ ਰਹੀ ਹਾਂ। ਕੀ ਹੁਣ ਦੋ ਮਿੰਟ ਗੱਲ ਹੋ ਸਕਦੀ ਹੈ?",
    "od": "ନମସ୍କାର, ମୁଁ {business} ତରଫରୁ AI ସହାୟକ କହୁଛି। ଏବେ ଦୁଇ ମିନିଟ କଥା ହୋଇପାରିବ କି?",
}

# Opening line when the agent answers a call to the business.
INBOUND_GREETINGS: dict[str, str] = {
    "hi": "नमस्ते, {business} में आपका स्वागत है। मैं AI सहायक हूँ, बताइए मैं आपकी क्या मदद कर सकती हूँ?",
    "en": "Hello, thank you for calling {business}. I am an AI assistant, how can I help you?",
    "te": "నమస్కారం, {business}కి కాల్ చేసినందుకు ధన్యవాదాలు. నేను AI అసిస్టెంట్‌ని, మీకు ఎలా సహాయం చేయగలను?",
    "ta": "வணக்கம், {business}-க்கு அழைத்ததற்கு நன்றி. நான் AI உதவியாளர், உங்களுக்கு எப்படி உதவலாம்?",
    "kn": "ನಮಸ್ಕಾರ, {business}ಗೆ ಕರೆ ಮಾಡಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು. ನಾನು AI ಸಹಾಯಕಿ, ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
    "ml": "നമസ്കാരം, {business}-ലേക്ക് വിളിച്ചതിന് നന്ദി. ഞാൻ AI സഹായിയാണ്, എങ്ങനെ സഹായിക്കാം?",
    "mr": "नमस्कार, {business} ला कॉल केल्याबद्दल धन्यवाद. मी AI सहाय्यक आहे, मी तुमची काय मदत करू?",
    "gu": "નમસ્તે, {business} માં ફોન કરવા બદલ આભાર. હું AI સહાયક છું, હું તમારી શું મદદ કરી શકું?",
    "bn": "নমস্কার, {business}-এ ফোন করার জন্য ধন্যবাদ। আমি AI সহকারী, কীভাবে সাহায্য করতে পারি?",
    "pa": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ, {business} ਨੂੰ ਫ਼ੋਨ ਕਰਨ ਲਈ ਧੰਨਵਾਦ। ਮੈਂ AI ਸਹਾਇਕ ਹਾਂ, ਮੈਂ ਤੁਹਾਡੀ ਕੀ ਮਦਦ ਕਰ ਸਕਦੀ ਹਾਂ?",
    "od": "ନମସ୍କାର, {business}କୁ ଫୋନ କରିଥିବାରୁ ଧନ୍ୟବାଦ। ମୁଁ AI ସହାୟକ, ମୁଁ କିପରି ସାହାଯ୍ୟ କରିପାରିବି?",
}

# Said in front of a business's own opening line when it does not say "AI".
AI_DISCLOSURE: dict[str, str] = {
    "hi": "मैं {business} की AI सहायक हूँ।",
    "en": "I am an AI assistant for {business}.",
    "te": "నేను {business} AI అసిస్టెంట్‌ని.",
    "ta": "நான் {business}-இன் AI உதவியாளர்.",
    "kn": "ನಾನು {business}ನ AI ಸಹಾಯಕಿ.",
    "ml": "ഞാൻ {business}-ന്റെ AI സഹായിയാണ്.",
    "mr": "मी {business} ची AI सहाय्यक आहे.",
    "gu": "હું {business} ની AI સહાયક છું.",
    "bn": "আমি {business}-এর AI সহকারী।",
    "pa": "ਮੈਂ {business} ਦੀ AI ਸਹਾਇਕ ਹਾਂ।",
    "od": "ମୁଁ {business}ର AI ସହାୟକ।",
}

RECORDING_NOTICE: dict[str, str] = {
    "hi": "गुणवत्ता के लिए यह कॉल रिकॉर्ड हो रही है।",
    "en": "This call is recorded for quality.",
    "te": "నాణ్యత కోసం ఈ కాల్ రికార్డ్ అవుతోంది.",
    "ta": "தரத்திற்காக இந்த அழைப்பு பதிவு செய்யப்படுகிறது.",
    "kn": "ಗುಣಮಟ್ಟಕ್ಕಾಗಿ ಈ ಕರೆ ರೆಕಾರ್ಡ್ ಆಗುತ್ತಿದೆ.",
    "ml": "ഗുണനിലവാരത്തിനായി ഈ കോൾ റെക്കോർഡ് ചെയ്യുന്നു.",
    "mr": "गुणवत्तेसाठी हा कॉल रेकॉर्ड होत आहे.",
    "gu": "ગુણવત્તા માટે આ કૉલ રેકોર્ડ થઈ રહ્યો છે.",
    "bn": "মানের জন্য এই কলটি রেকর্ড করা হচ্ছে।",
    "pa": "ਗੁਣਵੱਤਾ ਲਈ ਇਹ ਕਾਲ ਰਿਕਾਰਡ ਹੋ ਰਹੀ ਹੈ।",
    "od": "ଗୁଣବତ୍ତା ପାଇଁ ଏହି କଲ୍ ରେକର୍ଡ ହେଉଛି।",
}

# Said instead of a figure the agent was not given (see guard.py).
CONFIRM_LATER: dict[str, str] = {
    "hi": "यह सही आँकड़ा मैं पक्का करके आपको बताऊँगी, हमारी टीम आपको कॉल करेगी।",
    "en": "I will confirm that exact figure and our team will get back to you.",
    "te": "ఆ సరైన వివరం నిర్ధారించి మా టీమ్ మీకు తిరిగి కాల్ చేస్తుంది.",
    "ta": "அந்த சரியான விவரத்தை உறுதிசெய்து எங்கள் குழு உங்களை அழைக்கும்.",
    "kn": "ಆ ನಿಖರ ವಿವರವನ್ನು ಖಚಿತಪಡಿಸಿ ನಮ್ಮ ತಂಡ ನಿಮಗೆ ಕರೆ ಮಾಡುತ್ತದೆ.",
    "ml": "ആ കൃത്യമായ വിവരം ഉറപ്പാക്കി ഞങ്ങളുടെ ടീം തിരികെ വിളിക്കും.",
    "mr": "तो अचूक आकडा खात्री करून आमची टीम तुम्हाला कॉल करेल.",
    "gu": "એ ચોક્કસ આંકડો ખાતરી કરીને અમારી ટીમ તમને ફોન કરશે.",
    "bn": "সঠিক তথ্যটি নিশ্চিত করে আমাদের টিম আপনাকে ফোন করবে।",
    "pa": "ਉਹ ਸਹੀ ਅੰਕੜਾ ਪੱਕਾ ਕਰਕੇ ਸਾਡੀ ਟੀਮ ਤੁਹਾਨੂੰ ਫ਼ੋਨ ਕਰੇਗੀ।",
    "od": "ସେହି ସଠିକ ତଥ୍ୟ ନିଶ୍ଚିତ କରି ଆମ ଦଳ ଆପଣଙ୍କୁ ଫୋନ କରିବ।",
}

# Said while a person is being connected, and when no one can be connected.
TRANSFER_LINES: dict[str, str] = {
    "hi": "एक पल, मैं आपको हमारी टीम से जोड़ रही हूँ।",
    "en": "One moment, I am connecting you to our team.",
    "te": "ఒక్క క్షణం, మిమ్మల్ని మా టీమ్‌కి కలుపుతున్నాను.",
    "ta": "ஒரு நிமிடம், உங்களை எங்கள் குழுவுடன் இணைக்கிறேன்.",
    "kn": "ಒಂದು ಕ್ಷಣ, ನಿಮ್ಮನ್ನು ನಮ್ಮ ತಂಡಕ್ಕೆ ಸಂಪರ್ಕಿಸುತ್ತಿದ್ದೇನೆ.",
}
CALLBACK_LINES: dict[str, str] = {
    "hi": "अभी कोई उपलब्ध नहीं है, हमारी टीम आपको जल्दी कॉल करेगी।",
    "en": "No one is free right now, our team will call you back soon.",
    "te": "ప్రస్తుతం ఎవరూ అందుబాటులో లేరు, మా టీమ్ త్వరలో మీకు కాల్ చేస్తుంది.",
    "ta": "இப்போது யாரும் இல்லை, எங்கள் குழு விரைவில் உங்களை அழைக்கும்.",
    "kn": "ಈಗ ಯಾರೂ ಲಭ್ಯವಿಲ್ಲ, ನಮ್ಮ ತಂಡ ಶೀಘ್ರದಲ್ಲೇ ನಿಮಗೆ ಕರೆ ಮಾಡುತ್ತದೆ.",
}


def normalize(code: str | None) -> str:
    """'hi-IN', 'HI', 'hi' -> 'hi'. Unknown -> ValueError."""
    raw = (code or "").strip().lower().replace("_", "-")
    base = raw.split("-")[0]
    if base == "or":  # ISO code for Odia; Sarvam writes od
        base = "od"
    if base not in LOCALES:
        raise ValueError(f"language must be one of {sorted(LOCALES)}")
    return base


def line(table: dict[str, str], language: str, **values: str) -> str:
    template = table.get(language) or table["en"]
    return template.format(**values) if values else template
