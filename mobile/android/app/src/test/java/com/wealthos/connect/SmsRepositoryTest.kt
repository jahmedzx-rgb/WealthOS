package com.wealthos.connect

import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class SmsRepositoryTest {
    @Test
    fun financialOtpPromptIsNotUploadedBeforeCompletion() {
        val record = SmsRepository.fromNotification(
            "anb-bill-1",
            "anb",
            "Reason: Pay bill Don't share OTP Code: 4561 Amount:SAR 208.50",
            1_700_000_000_000,
            emptySet(),
        )

        assertNull(record)
    }

    @Test
    fun otpOnlyMessageIsNotUploaded() {
        assertNull(
            SmsRepository.fromNotification(
                "otp-only",
                "anb",
                "Don't share OTP Code: 4561",
                1_700_000_000_000,
                emptySet(),
            ),
        )
    }

    @Test
    fun everyApprovedSenderUsesTheSameFinancialCapturePath() {
        val senders = listOf("SNB", "anb", "SAB", "BSF", "alinma", "AlRajhiBank", "EmiratesNBD")

        senders.forEach { sender ->
            assertNotNull(
                "$sender should be captured",
                SmsRepository.fromNotification(
                    "purchase-$sender",
                    sender,
                    "Purchase amount SAR 25.00 using card 7304",
                    1_700_000_000_000,
                    emptySet(),
                ),
            )
        }
    }
}
