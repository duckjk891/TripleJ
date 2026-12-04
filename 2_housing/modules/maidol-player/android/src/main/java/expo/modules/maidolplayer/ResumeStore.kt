// v3.463 [CarResume] 마지막 재생(곡 목록·현재 곡·위치)을 폰에 저장 — 앱이 꺼져 있어도 차 블루투스 연결·
// 알림창 '최근 재생'에서 그 자리부터 다시 재생(Media3 재생 이어가기 onPlaybackResumption).
//
// 대표 결정(12-04 전달): 안드로이드 먼저, 유튜브 뮤직처럼 시동을 껐다 켜도 듣던 곡이 이어지게.
// 정책:
//  · 로그인한 사람만(JS 가 setResumeEnabled 로 알려 준다). 비회원 재생목록은 앱을 다시 켜면 버리는 기존 정책
//    (aidol-queue-playlist-policy)과 같게 — 꺼지면 저장분도 지운다. 로그아웃도 지운다.
//  · 비공개(미발매) 곡 주소에는 로그인 토큰(?token=)이 붙어 있어 폰 저장소에 남기지 않는다 — 그 곡은 빼고 저장.
//  · 오래된 저장분(30일 넘음)은 쓰지 않는다.
package expo.modules.maidolplayer

import android.content.Context
import android.content.SharedPreferences
import android.net.Uri
import android.util.Log
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import org.json.JSONArray
import org.json.JSONObject

internal data class ResumeSnapshot(val items: List<MediaItem>, val index: Int, val positionMs: Long)

internal object ResumeStore {
  private const val PREFS = "maidol_player_resume"
  private const val K_ENABLED = "enabled"
  private const val K_DATA = "data"
  private const val MAX_AGE_MS = 30L * 24 * 60 * 60 * 1000

  private fun prefs(ctx: Context): SharedPreferences =
    ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

  fun isEnabled(ctx: Context): Boolean = prefs(ctx).getBoolean(K_ENABLED, false)

  /** JS(로그인 여부) → 꺼지면 저장분도 즉시 지운다 */
  fun setEnabled(ctx: Context, enabled: Boolean) {
    val p = prefs(ctx)
    if (p.getBoolean(K_ENABLED, false) == enabled && (enabled || !p.contains(K_DATA))) return
    val e = p.edit().putBoolean(K_ENABLED, enabled)
    if (!enabled) e.remove(K_DATA)
    e.apply()
    Log.i(TAG, "[CarResume] enabled=$enabled")
  }

  private fun isPrivateUri(uri: Uri?): Boolean = uri?.getQueryParameter("token") != null

  /** 지금 목록 저장 — 목록이 비었으면(미니플레이어 닫기) 마지막 저장분을 그대로 둔다 */
  fun save(ctx: Context, player: Player) {
    if (!isEnabled(ctx)) return
    val n = player.mediaItemCount
    if (n == 0) return
    val cur = player.currentMediaItemIndex.coerceIn(0, n - 1)
    val arr = JSONArray()
    var index = -1
    var position = player.currentPosition.coerceAtLeast(0L)
    for (i in 0 until n) {
      val m = player.getMediaItemAt(i)
      val uri = m.localConfiguration?.uri ?: m.requestMetadata.mediaUri ?: continue
      if (isPrivateUri(uri)) continue
      if (i == cur) index = arr.length()
      else if (index < 0 && i > cur) { index = arr.length(); position = 0L } // 현재 곡이 비공개 → 다음 공개 곡 처음부터
      val md = m.mediaMetadata
      arr.put(
        JSONObject()
          .put("key", m.mediaId)
          .put("url", uri.toString())
          .put("title", md.title?.toString() ?: "")
          .put("artist", md.artist?.toString() ?: "")
          .put("artwork", md.artworkUri?.toString() ?: ""),
      )
    }
    if (arr.length() == 0) return
    if (index < 0) { index = arr.length() - 1; position = 0L } // 현재 곡 뒤에 공개 곡이 없음 → 마지막 공개 곡
    val data = JSONObject()
      .put("items", arr)
      .put("index", index)
      .put("positionMs", position)
      .put("savedAt", System.currentTimeMillis())
    prefs(ctx).edit().putString(K_DATA, data.toString()).apply()
  }

  fun load(ctx: Context): ResumeSnapshot? {
    if (!isEnabled(ctx)) return null
    val raw = prefs(ctx).getString(K_DATA, null) ?: return null
    return try {
      val o = JSONObject(raw)
      if (System.currentTimeMillis() - o.optLong("savedAt", 0L) > MAX_AGE_MS) return null
      val arr = o.getJSONArray("items")
      val items = (0 until arr.length()).map { i ->
        val it = arr.getJSONObject(i)
        buildItem(it.getString("key"), it.getString("url"), it.optString("title"), it.optString("artist"), it.optString("artwork"))
      }
      if (items.isEmpty()) return null
      val index = o.optInt("index", 0).coerceIn(0, items.size - 1)
      ResumeSnapshot(items, index, o.optLong("positionMs", 0L).coerceAtLeast(0L))
    } catch (e: Exception) {
      Log.w(TAG, "[CarResume] load failed: ${e.message}")
      null
    }
  }

  internal fun buildItem(key: String, url: String, title: String, artist: String, artwork: String?): MediaItem {
    val uri = Uri.parse(url)
    val md = MediaMetadata.Builder()
      .setTitle(title.ifBlank { "MAIDOL" })
      .setArtist(artist.ifBlank { "MAIDOL" })
      .setIsPlayable(true)
      .setIsBrowsable(false)
      .setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC)
    artwork?.takeIf { it.isNotBlank() }?.let { md.setArtworkUri(Uri.parse(it)) }
    return MediaItem.Builder()
      .setMediaId(key)
      .setUri(uri)
      .setMediaMetadata(md.build())
      .setRequestMetadata(MediaItem.RequestMetadata.Builder().setMediaUri(uri).build())
      .build()
  }
}
