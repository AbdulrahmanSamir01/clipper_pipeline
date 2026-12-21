import sys
from pipeline_runner import run_pipeline

def main():
    # قائمة القنوات المفعلة تلقائياً
    channels = [
        "ar/asamirtech",
        # "ar/abdo_ai",
        # "ar/abdo_economy",
        # "ar/abdo_kora",
        # "ar/orca",
        # "ar/almowaten_news",
        "ar/w2s2i",
        
#        "en/mrbeast"
    ]

    # المسار الاحتياطي للبرومبتات في حال عدم وجودها في مجلد القناة
    fallback = "ar/default"

    # دعم اختيار قناة واحدة و fallback عبر سطر الأوامر
    # مثال: python main.py ar/al_qesa ar/default
    if len(sys.argv) > 1:
        channels = [sys.argv[1]]
    if len(sys.argv) > 2:
        fallback = sys.argv[2]

    print(f"[*] Channels scheduled for execution: {channels} (Fallback: {fallback})")

    for channel in channels:
        try:
            run_pipeline(channel, fallback=fallback)
        except Exception as e:
            print(f"[-] Critical error encountered while processing channel '{channel}': {e}")

if __name__ == "__main__":
    main()
