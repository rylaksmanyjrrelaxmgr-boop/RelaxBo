#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_ar_translations_v5766.py -- v5.7.66
ترجمة أهم المفاتيح الناقصة في buttons_config_ar.json
"""
import json, sys
from pathlib import Path

FILE = Path("buttons_config_ar.json")
EN = Path("buttons_config_en.json")

T = {
"back_btn":"🔙 رجوع","cancel_btn":"❌ إلغاء","cancel_confirm":"❌ إلغاء",
"yes_btn":"✅ نعم","confirm_clear":"🧹 نعم، احذف الكل","yes_clear_all":"🧹 نعم، احذف الكل",
"settings_title":"⚙️ الإعدادات","error_occurred":"❌ حدث خطأ","deleted_success":"✅ تم الحذف",
"deleted_full":"✅ تم الحذف","added_success":"✅ تمت الإضافة","removed_success":"✅ تمت الإزالة",
"saved_success":"✅ تم الحفظ","save_failed":"❌ فشل الحفظ","send_failed":"❌ فشل الإرسال",
"fetch_failed":"❌ فشل في جلب البيانات","execution_failed":"❌ فشل التنفيذ",
"unexpected_error":"❌ خطأ غير متوقع، حاول مرة أخرى","not_available":"⚠️ غير متوفرة",
"not_authorized":"❌ غير مصرّح","unauthorized":"⛔ غير مصرّح.","no_permission":"❌ لا صلاحية",
"insufficient_permissions":"صلاحيات غير كافية","wait_moment":"⚠️ انتظر لحظة",
"invalid_data":"❌ بيانات غير صحيحة","invalid_format":"❌ صيغة غير صحيحة",
"invalid_id":"❌ معرّف غير صحيح","invalid_number":"❌ رقم غير صحيح","invalid_value":"❌ قيمة غير صحيحة",
"invalid_url":"❌ رابط غير صحيح أو غير آمن","invalid_channel":"❌ قناة غير صحيحة",
"channel_not_found":"❌ القناة غير موجودة!","user_not_found_full":"❌ المستخدم غير موجود",
"ban":"🚫 حظر","ban_btn":"🚫 حظر","banned_success":"✅ تم الحظر",
"mute":"🔇 كتم","mute_btn":"🔇 كتم","muted_success":"✅ تم الكتم",
"kick":"👢 طرد","kick_btn":"👢 طرد","kicked_success":"✅ تم الطرد",
"restrict":"🔒 تقييد","restrict_btn":"🔒 تقييد","restricted_success":"✅ تم التقييد",
"unban_btn":"🔓 إلغاء الحظر","unbanned_success":"✅ تم إلغاء الحظر",
"no_penalty":"🚫 لا عقوبة","no_penalty_btn":"🚫 لا عقوبة","penalty_type":"نوع العقوبة",
"penalty_type_btn":"نوع العقوبة","penalty_duration":"⏱️ مدة العقوبة","permanent":"دائم",
"enabled":"مفعّل","disabled":"معطّل","toggle":"🔘 تشغيل/إيقاف",
"status":"📊 الحالة","duration":"المدة","text":"نص",
"day":"يوم واحد","days":"أيام","hour":"ساعة واحدة","week":"أسبوع واحد","month":"شهر واحد",
"ten_days":"عشرة أيام","half_hour":"نصف ساعة","seconds":"ثواني",
"duration_day":"يوم","duration_days":"{days} أيام","duration_hour":"ساعة","duration_hours":"{hours} ساعة",
"duration_minutes":"{minutes} دقيقة","duration_seconds":"{seconds} ثانية","duration_week":"أسبوع","duration_month":"شهر",
"duration_permanent":"دائم","duration_ten_days":"عشرة أيام","duration_half_hour":"نصف ساعة",
"admin_panel":"👑 لوحة الأدمن","admin_logs":"📋 سجلات الأدمن","admin_logs_title":"📋 سجلات الأدمن",
"open_admin_panel":"👑 لوحة الأدمن\n\nاضغط الزر أدناه:","groups_title":"👥 مجموعاتي",
"your_channels":"📡 قنواتك:","your_posts":"📋 منشوراتك:","next_btn":"التالي ➡️","prev_btn":"⬅️ السابق",
"finish_btn":"✅ تم","add_btn":"➕ إضافة","remove_btn":"🗑️ إزالة","delete_all_btn":"🗑️ حذف الكل",
"delete_word":"🗑️ حذف كلمة","add_word":"➕ أضف كلمة","word_added":"✅ تمت إضافة الكلمة: {word}",
"word_exists":"❌ الكلمة موجودة بالفعل","empty_keyword":"❌ الكلمة فارغة","empty_message":"❌ رسالة فارغة",
"choose_language":"🌐 اختر اللغة:","current_language":"الحالي","help_title":"📚 المساعدة",
"help_text":"📚 <b>المساعدة</b>\n\n🏠 /start - القائمة الرئيسية\n💳 /subscribe - الاشتراك\n🎁 /trial - تجربة مجانية\n📞 /support - الدعم",
"subscription_active":"✅ نشط","subscription_inactive":"❌ غير نشط","subscription_expired":"❌ انتهى اشتراكك!",
"subscription_required_short":"❌ اشتراك نشط مطلوب","trial_activated":"🎉 تم تفعيل التجربة المجانية! المدة: {days} أيام",
"trial_used":"❌ لقد استخدمت التجربة المجانية بالفعل","trial_failed":"❌ فشل في تفعيل التجربة",
"backup_done":"✅ تم النسخ الاحتياطي","backup_failed":"❌ فشل النسخ الاحتياطي","backup_start":"⏳ جاري النسخ الاحتياطي...",
"publish_success":"✅ تم النشر","publish_failed":"❌ فشل النشر","publish_started":"✅ بدأ النشر",
"post_added":"✅ تمت إضافة المنشور","post_deleted":"✅ تم الحذف","posts_cleared":"✅ تم حذف كل المنشورات",
"cache_refreshed":"🔄 تم تحديث الكاش","channel_deleted":"✅ تم الحذف","channel_selected":"✅ تم تحديد القناة!",
"channels_activated":"✅ تم تفعيل كل القنوات","groups_unbanned":"✅ تم إلغاء حظر كل المجموعات",
"export_btn":"📤 تصدير","import_btn":"📥 استيراد","pin_btn":"📌 تثبيت","pinned_success":"✅ تم التثبيت",
"pin_failed":"❌ فشل التثبيت","log_btn":"📋 السجل","check_sub_btn":"✅ تحقق",
"activate_all_btn":"✅ تفعيل الكل","deactivate_all_btn":"🔴 تعطيل الكل","activate_all_confirmation":"⚠️ تفعيل كل إعدادات الأمان؟",
"deactivate_all_confirmation":"⚠️ تعطيل كل إعدادات الأمان؟","applying_changes":"⏳ جاري تطبيق التغييرات...",
"violation_banned_word":"🚫 كلمة محظورة","violation_link":"🚫 الروابط غير مسموحة","violation_mention":"🚫 الإشارات (@) غير مسموحة",
"violation_photo":"📷 الصور غير مسموحة","violation_video":"🎬 الفيديوهات غير مسموحة","violation_audio":"🎵 الملفات الصوتية غير مسموحة",
"violation_voice":"🎤 الرسائل الصوتية غير مسموحة","violation_sticker":"🖼️ الملصقات غير مسموحة",
"violation_forwarded":"↩️ الرسائل المُوجَّهة غير مسموحة","violation_flood":"🌊 إرسال رسائل سريع جداً (فلود)",
"violation_max_len":"📏 الرسالة طويلة جداً","violation_spam_score":"🚫 تم اكتشاف رسالة سبام/إعلانية","violation_warning_title":"⚠️ <b>تحذير</b>",
"violation_count_label":"📊 عدد المخالفات","violation_delete_notice":"⏳ سيتم حذف هذه الرسالة خلال 10 ثواني",
"warn_count":"🔢 عدد التحذيرات","warn_count_btn":"🔢 عدد التحذيرات","warn_count_set":"✅ تم ضبط عدد التحذيرات: {count}",
"warn_count_title":"🔢 <b>التحذيرات قبل العقوبة</b>","warned_success":"⚠️ تحذير {count}",
"auto_reply_status_enabled":"✅ مفعّل","auto_reply_status_disabled":"❌ معطّل","auto_reply_reset_success":"✅ تم حذف كل الردود",
"no_channels":"📭 لا توجد قنوات","no_groups":"📭 لا توجد مجموعات","no_posts":"📭 لا توجد منشورات",
"no_replies":"📭 لا توجد ردود","no_data":"📭 لا يوجد","no_backups":"📭 لا توجد نسخ احتياطية",
"no_tickets":"📭 لا توجد تذاكر","no_banned_users":"📭 لا يوجد مستخدمون محظورون","no_admins":"📭 لا أحد",
}

def main():
    if not FILE.exists(): print("❌ file missing"); return 1
    c = FILE.read_text(encoding="utf-8")
    if "إلغاء الحظر" in c: print("✅ SKIP"); return 0
    d = json.loads(c)
    a = 0
    for k, v in T.items():
        if "texts" not in d: d["texts"] = {}
        d["texts"][k] = v
        a += 1
    FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ Applied {a} Arabic translations")
    return 0

if __name__ == "__main__": sys.exit(main())
