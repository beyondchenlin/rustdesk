package com.carriez.flutter_hbb

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import android.util.Base64
import androidx.annotation.Keep
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Account secrets use a non-exportable OS key and are excluded from app backups. */
@Keep
class BkAccountCredentialStore(private val context: Context) {
    private val lock = Any()
    private val safeName = Regex("[a-fA-F0-9]{64}")
    private val alias = "BKRemoteAccountCredentialsV2"

    @Keep
    fun request(raw: String): String = synchronized(lock) {
        try {
            require(Build.VERSION.SDK_INT >= 23 && raw.length <= 8192)
            val request = JSONObject(raw)
            val scope = request.getString("scope")
            require(safeName.matches(scope))
            val root = File(context.noBackupFilesDir, "bk-account-credentials-v2")
            val directory = File(root, scope)
            val op = request.getString("op")
            if (op == "clear") {
                if (directory.exists()) require(directory.deleteRecursively())
                return@synchronized JSONObject().put("ok", true).toString()
            }
            val key = request.getString("key")
            require(safeName.matches(key))
            val file = File(directory, key)
            val storage = AtomicFile(file)
            val result = JSONObject().put("ok", true)
            when (op) {
                "read" -> {
                    if (!file.exists() && !File(file.path + ".bak").exists()) {
                        result.put("value", JSONObject.NULL)
                    } else {
                        val bytes = storage.openRead().use { input ->
                            val output = java.io.ByteArrayOutputStream()
                            val buffer = ByteArray(1024)
                            while (true) {
                                val count = input.read(buffer)
                                if (count < 0) break
                                output.write(buffer, 0, count)
                                require(output.size() <= 2600)
                            }
                            output.toByteArray()
                        }
                        require(bytes.size >= 29 && bytes[0] == 1.toByte())
                        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                        cipher.init(Cipher.DECRYPT_MODE, secretKey(false),
                            GCMParameterSpec(128, bytes.copyOfRange(1, 13)))
                        cipher.updateAAD("$scope/$key".toByteArray(Charsets.UTF_8))
                        val clear = cipher.doFinal(bytes.copyOfRange(13, bytes.size))
                        require(clear.size <= 2560)
                        result.put("value", Base64.encodeToString(clear, Base64.NO_WRAP))
                        clear.fill(0)
                    }
                }
                "write" -> {
                    val clear = Base64.decode(request.getString("value"), Base64.NO_WRAP)
                    require(clear.isNotEmpty() && clear.size <= 2560)
                    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                    cipher.init(Cipher.ENCRYPT_MODE, secretKey(true))
                    cipher.updateAAD("$scope/$key".toByteArray(Charsets.UTF_8))
                    val ciphertext = try { cipher.doFinal(clear) } finally { clear.fill(0) }
                    require(cipher.iv.size == 12)
                    require(directory.isDirectory || directory.mkdirs())
                    val stream = storage.startWrite()
                    try {
                        stream.write(byteArrayOf(1))
                        stream.write(cipher.iv)
                        stream.write(ciphertext)
                        storage.finishWrite(stream)
                    } catch (error: Exception) {
                        storage.failWrite(stream)
                        throw error
                    }
                }
                "remove" -> {
                    storage.delete()
                    BkAccountCredentialFiles.requireRemoved(file)
                }
                else -> error("Unsupported operation")
            }
            result.toString()
        } catch (_: Exception) {
            JSONObject().put("ok", false).toString()
        }
    }

    private fun secretKey(create: Boolean): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = store.getKey(alias, null)
        if (existing is SecretKey) return existing
        check(create)
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setRandomizedEncryptionRequired(true)
            .build())
        return generator.generateKey()
    }
}
