package com.wealthos.connect

import java.time.Instant

data class SmsRecord(val sourceId: String, val sender: String, val body: String, val receivedAt: Long) {
    val receivedAtIso: String get() = Instant.ofEpochMilli(receivedAt).toString()
}

object SmsRepository {
    private val financial = Regex("transaction|purchase|payment|card|credit|debit|transfer|deposit|withdraw|balance|amount|sar|usd|عملية|شراء|دفع|سداد|بطاقة|ائتمان|مدى|حوالة|تحويل|إيداع|ايداع|سحب|رصيد|مبلغ|خصم|مشتريات|رسوم|راتب|توزيع|استلام", RegexOption.IGNORE_CASE)
    private val otp = Regex(
        "(?:\\botp\\b|one[\\s-]*time\\s+(?:password|passcode|code)|" +
            "(?:verification|authentication|authorization|security|secure|access|login|sign[\\s-]*in)\\s+(?:code|password|passcode)|" +
            "(?:code|password|passcode)\\s*(?:is|:|：)\\s*\\d{4,10}|" +
            "(?:do\\s*not|don['’]?t|never)\\s+share.{0,45}(?:otp|code|password|passcode)|" +
            "رمز(?:ك)?\\s*(?:التحقق|التأكيد|التفعيل|التنشيط|الدخول|الأمان|الامان|المصادقة|التوثيق|المرور|السري|المؤقت|لمرة\\s+واحدة)|" +
            "(?:الرمز|الكود)\\s*(?:السري|المؤقت|الخاص\\s+بك|للدخول|للتحقق|للتأكيد|لإتمام|لاتمام)|" +
            "(?:كلمة|رقم)\\s*(?:المرور|السر|السري)\\s*(?:المؤقت(?:ة)?|لمرة\\s+واحدة)?|" +
            "(?:لا\\s*تقم\\s*بمشاركة|لا\\s*(?:تشارك|تفصح|تعطي|ترسل)|عدم\\s*مشاركة).{0,50}(?:رمز|كود|كلمة\\s+المرور|الرقم\\s+السري)|" +
            "(?:رمز|كود)\\s*(?:العملية|الأمان|الامان|المصادقة|التوثيق))",
        RegexOption.IGNORE_CASE,
    )

    fun fromNotification(sourceId: String, sender: String, body: String, receivedAt: Long, senders: Set<String>): SmsRecord? {
        val normalizedSenders = senders.map { it.trim().lowercase() }.filter { it.isNotBlank() }.toSet()
        val cleanSender = sender.trim()
        val cleanBody = body.trim()
        if (cleanBody.isBlank() || otp.containsMatchIn(cleanBody) || !financial.containsMatchIn(cleanBody)) return null
        if (normalizedSenders.isNotEmpty() && cleanSender.lowercase() !in normalizedSenders) return null
        return SmsRecord(sourceId, cleanSender, cleanBody, receivedAt)
    }
}
