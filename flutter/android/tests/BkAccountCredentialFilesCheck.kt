package com.carriez.flutter_hbb

import java.io.File
import java.nio.file.Files

/** Plain JVM check; it does not claim an Android KeyStore device test. */
fun main() {
    val directory = Files.createTempDirectory("bk-account-credential-delete-").toFile()
    try {
        val file = File(directory, "synthetic-record")
        BkAccountCredentialFiles.requireRemoved(file)
        for (suffix in listOf("", ".bak", ".new")) {
            val retained = File(file.path + suffix)
            retained.writeText("synthetic ciphertext")
            var rejected = false
            try {
                BkAccountCredentialFiles.requireRemoved(file)
            } catch (_: IllegalArgumentException) {
                rejected = true
            }
            check(rejected) { "A retained credential artifact was reported removed" }
            check(retained.delete())
            BkAccountCredentialFiles.requireRemoved(file)
        }
        println("PASS: absent records and each retained atomic-file artifact checked")
    } finally {
        check(directory.deleteRecursively())
    }
}
