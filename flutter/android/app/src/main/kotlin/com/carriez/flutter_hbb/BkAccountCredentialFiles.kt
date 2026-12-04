package com.carriez.flutter_hbb

import java.io.File

/** AtomicFile.delete has no success result, so inspect every recovery artifact. */
internal object BkAccountCredentialFiles {
    fun requireRemoved(file: File) {
        require(listOf(file, File(file.path + ".bak"), File(file.path + ".new")).none { it.exists() })
    }
}
