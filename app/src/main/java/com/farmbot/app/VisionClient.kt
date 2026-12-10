package com.farmbot.app

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PointF
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import kotlin.math.roundToInt

sealed class Action {
    data class Tap(val x: Float, val y: Float, val repeat: Int = 1) : Action()
    data class Swipe(val points: List<PointF>) : Action()
    object ZoomOut : Action()
}

enum class Goal { SURVEY, FARM, SELL }

data class BotSettings(val crop: String, val sellPrice: Int, val keepInSilo: Int)

data class Decision(
    val screen: String,
    val actions: List<Action>,
    val nextCheckSeconds: Int,
    val note: String,
    val goalDone: Boolean,
    val ripeFields: List<PointF>,
    val emptyFields: List<PointF>,
    val growingCount: Int,
    val fieldsHidden: Boolean,
    val raw: String,
    val imageWidth: Int,
    val imageHeight: Int,
)

class VisionClient(private val apiKey: String, private val model: String) {

    companion object {
        private const val SEND_WIDTH = 1024
        private const val GRID = 64
        // رابط LLMsRelay
        private const val BASE_URL = "https://api.llmsrelay.com/v1/messages"
    }

    fun decide(frame: Bitmap, goal: Goal, settings: BotSettings, history: List<String>, survey: String? = null): Decision {
        val w = SEND_WIDTH
        val h = (frame.height * SEND_WIDTH.toFloat() / frame.width).roundToInt()
        val image = drawGrid(Bitmap.createScaledBitmap(frame, w, h, true))

        val jpeg = ByteArrayOutputStream().also { image.compress(Bitmap.CompressFormat.JPEG, 80, it) }
        val b64 = Base64.encodeToString(jpeg.toByteArray(), Base64.NO_WRAP)

        val historyText = if (history.isEmpty()) "(none yet)"
        else history.mapIndexed { i, s -> "${i + 1}. $s" }.joinToString("\n")

        val goalText = when (goal) {
            Goal.SURVEY -> "CURRENT GOAL: SURVEY - do not harvest or plant yet. List every field: which have ripe ${settings.crop}, which are empty, how many are still growing."
            Goal.FARM -> "CURRENT GOAL: FARM - harvest ripe ${settings.crop} and replant empty fields with ${settings.crop}."
            Goal.SELL -> "CURRENT GOAL: SELL - your only job is to OPEN the roadside shop (tap the market stall with the red-and-white awning). The bot does the selling itself once the shop window is open. If a different window is open, close it with its red X first."
        }
        val userText = """
            $goalText
            ${survey ?: ""}
            Your recent steps (oldest first):
            $historyText

            What should happen next? Reply with JSON only.
        """.trimIndent()

        val body = JSONObject()
            .put("model", model)
            .put("max_tokens", 1024)
            .put("system", systemPrompt(w, h, settings))
            .put("messages", JSONArray().put(
                JSONObject().put("role", "user").put("content", JSONArray()
                    .put(JSONObject().put("type", "image").put("source", JSONObject()
                        .put("type", "base64").put("media_type", "image/jpeg").put("data", b64)))
                    .put(JSONObject().put("type", "text").put("text", userText)))
            ))

        val conn = (URL(BASE_URL).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 20_000
            readTimeout = 60_000
            doOutput = true
            setRequestProperty("Authorization", "Bearer $apiKey")
            setRequestProperty("x-api-key", apiKey)
            setRequestProperty("anthropic-version", "2023-06-01")
            setRequestProperty("content-type", "application/json")
        }
        conn.outputStream.use { it.write(body.toString().toByteArray()) }
        val code = conn.responseCode
        val response = (if (code in 200..299) conn.inputStream else conn.errorStream)
            ?.bufferedReader()?.use { it.readText() } ?: ""
        conn.disconnect()
        if (code !in 200..299) throw IOException("Relay error $code: ${response.take(300)}")

        val content = JSONObject(response).getJSONArray("content")
        val text = buildString {
            for (i in 0 until content.length()) {
                val part = content.getJSONObject(i)
                if (part.optString("type") == "text") append(part.optString("text"))
            }
        }
        return parse(text, w, h)
    }

    fun locate(frame: Bitmap, what: String): PointF? {
        val w = SEND_WIDTH
        val h = (frame.height * SEND_WIDTH.toFloat() / frame.width).roundToInt()
        val image = drawGrid(Bitmap.createScaledBitmap(frame, w, h, true))
        val jpeg = ByteArrayOutputStream().also { image.compress(Bitmap.CompressFormat.JPEG, 85, it) }
        val b64 = Base64.encodeToString(jpeg.toByteArray(), Base64.NO_WRAP)
        val prompt = "Hay Day screenshot, $w x $h pixels, faint grid every $GRID px labelled with coordinates. " +
            "Find $what. Reply with ONLY JSON {\"x\":..,\"y\":..} giving its centre in pixels, or {\"x\":-1,\"y\":-1} if it is not visible."
        val body = JSONObject().put("model", model).put("max_tokens", 60).put("messages", JSONArray().put(
            JSONObject().put("role", "user").put("content", JSONArray()
                .put(JSONObject().put("type", "image").put("source", JSONObject()
                    .put("type", "base64").put("media_type", "image/jpeg").put("data", b64)))
                .put(JSONObject().put("type", "text").put("text", prompt)))))
        val conn = (URL(BASE_URL).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"; connectTimeout = 15_000; readTimeout = 40_000; doOutput = true
            setRequestProperty("Authorization", "Bearer $apiKey")
            setRequestProperty("x-api-key", apiKey)
            setRequestProperty("anthropic-version", "2023-06-01")
            setRequestProperty("content-type", "application/json")
        }
        conn.outputStream.use { it.write(body.toString().toByteArray()) }
        if (conn.responseCode !in 200..299) { conn.disconnect(); return null }
        val text = conn.inputStream.bufferedReader().use { it.readText() }
        conn.disconnect()
        val reply = JSONObject(text).getJSONArray("content").optJSONObject(0)?.optString("text") ?: return null
        val a = reply.indexOf('{'); val b = reply.lastIndexOf('}')
        if (a < 0 || b <= a) return null
        val j = JSONObject(reply.substring(a, b + 1))
        val x = j.optDouble("x", -1.0).toFloat(); val y = j.optDouble("y", -1.0).toFloat()
        if (x < 0 || y < 0 || x > w || y > h) return null
        return PointF(x * frame.width / w, y * frame.height / h)
    }

    fun labelObjects(img: Bitmap): JSONArray? {
        val w = img.width; val h = img.height
        val gridded = drawGrid(img)
        val jpeg = ByteArrayOutputStream().also { gridded.compress(Bitmap.CompressFormat.JPEG, 85, it) }
        val b64 = Base64.encodeToString(jpeg.toByteArray(), Base64.NO_WRAP)
        val prompt = """
            Hay Day screenshot, $w x $h pixels, faint grid every $GRID px labelled with coordinates.
            Draw a tight bounding box around EVERY visible instance of these objects (use exactly these labels):
            field_ripe, field_growing, field_empty, sickle, seed_wheat, seed_corn, seed_carrot, seed_soybean,
            seed_sugarcane, seed_other, plus_button, speedup_button, diamond_button, close_x, shop_stall,
            crate_empty, crate_listed, crate_sold, price_min_button, advertise_button, put_on_sale_button,
            popup_window, silo, barn, truck.
            Reply with ONLY JSON: {"objects":[{"label":"field_ripe","x1":0,"y1":0,"x2":0,"y2":0}]}
        """.trimIndent()
        val body = JSONObject().put("model", model).put("max_tokens", 4096).put("messages", JSONArray().put(
            JSONObject().put("role", "user").put("content", JSONArray()
                .put(JSONObject().put("type", "image").put("source", JSONObject()
                    .put("type", "base64").put("media_type", "image/jpeg").put("data", b64)))
                .put(JSONObject().put("type", "text").put("text", prompt)))))
        val conn = (URL(BASE_URL).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"; connectTimeout = 15_000; readTimeout = 120_000; doOutput = true
            setRequestProperty("Authorization", "Bearer $apiKey")
            setRequestProperty("x-api-key", apiKey)
            setRequestProperty("anthropic-version", "2023-06-01")
            setRequestProperty("content-type", "application/json")
        }
        conn.outputStream.use { it.write(body.toString().toByteArray()) }
        if (conn.responseCode !in 200..299) { conn.disconnect(); return null }
        val text = conn.inputStream.bufferedReader().use { it.readText() }
        conn.disconnect()
        val reply = JSONObject(text).getJSONArray("content").optJSONObject(0)?.optString("text") ?: return null
        val a = reply.indexOf('{'); val b = reply.lastIndexOf('}')
        if (a < 0 || b <= a) return null
        return runCatching { JSONObject(reply.substring(a, b + 1)).getJSONArray("objects") }.getOrNull()
    }

    fun readNumber(crop: Bitmap): Int? {
        val big = Bitmap.createScaledBitmap(crop, crop.width * 3, crop.height * 3, true)
        val png = ByteArrayOutputStream().also { big.compress(Bitmap.CompressFormat.PNG, 100, it) }
        val b64 = Base64.encodeToString(png.toByteArray(), Base64.NO_WRAP)
        val body = JSONObject()
            .put("model", model)
            .put("max_tokens", 10)
            .put("messages", JSONArray().put(
                JSONObject().put("role", "user").put("content", JSONArray()
                    .put(JSONObject().put("type", "image").put("source", JSONObject()
                        .put("type", "base64").put("media_type", "image/png").put("data", b64)))
                    .put(JSONObject().put("type", "text").put("text",
                        "This is a crop from the game Hay Day showing an item count. Reply with only the number, digits only.")))
            ))
        val conn = (URL(BASE_URL).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"; connectTimeout = 15_000; readTimeout = 30_000; doOutput = true
            setRequestProperty("Authorization", "Bearer $apiKey")
            setRequestProperty("x-api-key", apiKey)
            setRequestProperty("anthropic-version", "2023-06-01")
            setRequestProperty("content-type", "application/json")
        }
        conn.outputStream.use { it.write(body.toString().toByteArray()) }
        if (conn.responseCode !in 200..299) { conn.disconnect(); return null }
        val text = conn.inputStream.bufferedReader().use { it.readText() }
        conn.disconnect()
        val reply = JSONObject(text).getJSONArray("content").optJSONObject(0)?.optString("text") ?: return null
        return Regex("\\d+").find(reply)?.value?.toIntOrNull()
    }

    private fun parse(text: String, w: Int, h: Int): Decision {
        val start = text.indexOf('{')
        val end = text.lastIndexOf('}')
        if (start < 0 || end <= start) throw IOException("Model reply had no JSON: ${text.take(200)}")
        val json = JSONObject(text.substring(start, end + 1))

        val actions = mutableListOf<Action>()
        val arr = json.optJSONArray("actions") ?: JSONArray()
        for (i in 0 until arr.length()) {
            val a = arr.optJSONObject(i) ?: continue
            when (a.optString("type")) {
                "tap" -> {
                    val x = a.optDouble("x", -1.0).toFloat()
                    val y = a.optDouble("y", -1.0).toFloat()
                    val repeat = a.optInt("repeat", 1).coerceIn(1, 60)
                    if (x in 0f..w.toFloat() && y in 0f..h.toFloat()) actions += Action.Tap(x, y, repeat)
                }
                "zoom_out" -> actions += Action.ZoomOut
                "swipe" -> {
                    val pts = a.optJSONArray("points") ?: continue
                    val list = mutableListOf<PointF>()
                    for (j in 0 until pts.length()) {
                        val p = pts.optJSONArray(j) ?: continue
                        val x = p.optDouble(0, -1.0).toFloat()
                        val y = p.optDouble(1, -1.0).toFloat()
                        if (x in 0f..w.toFloat() && y in 0f..h.toFloat()) list += PointF(x, y)
                    }
                    if (list.size >= 2) actions += Action.Swipe(list.take(40))
                }
            }
        }
        fun points(key: String): List<PointF> {
            val arr2 = json.optJSONArray(key) ?: return emptyList()
            val out = mutableListOf<PointF>()
            for (i in 0 until arr2.length()) {
                val p = arr2.optJSONArray(i) ?: continue
                val x = p.optDouble(0, -1.0).toFloat()
                val y = p.optDouble(1, -1.0).toFloat()
                if (x in 0f..w.toFloat() && y in 0f..h.toFloat()) out += PointF(x, y)
            }
            return out
        }
        return Decision(
            screen = json.optString("screen", "unknown"),
            actions = actions.take(10),
            nextCheckSeconds = json.optInt("next_check_seconds", 30),
            note = json.optString("note", ""),
            goalDone = json.optBoolean("goal_done", false),
            ripeFields = points("ripe_fields"),
            emptyFields = points("empty_fields"),
            growingCount = json.optInt("growing_count", 0),
            fieldsHidden = json.optBoolean("fields_hidden", false),
            raw = text,
            imageWidth = w,
            imageHeight = h,
        )
    }

    private fun drawGrid(src: Bitmap): Bitmap {
        val bmp = src.copy(Bitmap.Config.ARGB_8888, true)
        val c = Canvas(bmp)
        val line = Paint().apply { color = Color.argb(70, 255, 255, 255); strokeWidth = 1f }
        val label = Paint().apply {
            color = Color.WHITE; textSize = 12f; isAntiAlias = true
            setShadowLayer(2f, 1f, 1f, Color.BLACK)
        }
        var x = GRID
        while (x < bmp.width) {
            c.drawLine(x.toFloat(), 0f, x.toFloat(), bmp.height.toFloat(), line)
            c.drawText(x.toString(), x + 2f, 12f, label)
            x += GRID
        }
        var y = GRID
        while (y < bmp.height) {
            c.drawLine(0f, y.toFloat(), bmp.width.toFloat(), y.toFloat(), line)
            c.drawText(y.toString(), 2f, y - 2f, label)
            y += GRID
        }
        return bmp
    }

    private fun systemPrompt(w: Int, h: Int, st: BotSettings) = """
        You play Hay Day for the user. Each turn you get a screenshot of the game, $w x $h pixels, with a faint grid: lines every $GRID px, labelled with pixel coordinates along the top and left edges. The user message says the CURRENT GOAL. Work only on that goal and decide the next actions.

        GOAL: SURVEY
        - Look carefully at EVERY field on screen before anything is harvested. Return no tap actions.
        - ripe_fields: the centre of every field with ripe ${st.crop} (tall golden-yellow stalks, ready to cut).
        - empty_fields: the centre of every empty field (bare brown soil).
        - growing_count: how many fields still have green, unripe crops.
        - fields_hidden: true if some fields are cut off at a screen edge or hidden behind buildings/menus.
        - Close any pop-up first.

        GOAL: FARM
        - Close any open window with its red X first.
        - Harvest: tap ONE field with ripe ${st.crop}. Swipe starting ON the sickle over every ripe field.
        - Plant: tap ONE empty field. Swipe starting ON the ${st.crop} seed over every empty field.
        - Set goal_done true when everything is growing.

        GOAL: SELL
        - Open the roadside shop. Tap sold crates to collect coins. Tap empty crates.
        - Pick ${st.crop}, leave at least ${st.keepInSilo}, set price to ${st.sellPrice}, tap "Put on sale".
        - Close everything and set goal_done true.

        Always:
        - NEVER spend diamonds, buy anything, or confirm purchases.
        - Pop-ups: close them with X, OK, Continue or Collect.
        - Reply with ONLY this JSON:
        {"screen":"farm|sickle_menu|seed_menu|shop|sale_screen|popup|loading|not_hayday|unknown","actions":[{"type":"tap","x":0,"y":0,"repeat":1},{"type":"swipe","points":[[0,0],[0,0]]},{"type":"zoom_out"}],"goal_done":false,"ripe_fields":[[0,0]],"empty_fields":[[0,0]],"growing_count":0,"fields_hidden":false,"next_check_seconds":0,"note":"one short sentence"}
    """.trimIndent()
}
