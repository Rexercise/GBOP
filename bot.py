from gbop_voice_web.market_watch import WATCH_TOOLS, WATCH_NAMES, WATCH_PROMPT, watch_tool, init_watches
from gbop_voice_web.journal_recall import history as recall_journal_history, send_history as send_journal_history, JOURNAL_RECALL_TOOLS, JOURNAL_RECALL_PROMPT, RECALL_SELECTORS
from gbop_voice_web.delivery_receipts import DELIVERY_TOOLS, DELIVERY_PROMPT, delivery_status
from gbop_voice_web.midpoint_preferences import TOOLS as MIDPOINT_TOOLS, MIDPOINT_PROMPT
from gbop_voice_web.glasses_support import GLASSES_TOOL, get_glasses_help
import os
import logging
from array import array
import sys
import hashlib
import base64
import wave
import time
import threading
import re
import json
import math
import asyncio
from typing import Literal
from gbop_voice_web.voice_runtime import VOICE_TRUNCATION, VoiceRateLimitRecovery
from gbop_voice_web.voice_payload import voice_tool_payload
from gbop_voice_web.discord_controls import (
    VOICE_HELP, summon_requested, in_voice_channel, private_room_owner, pick_voice_guild, voice_readiness,
    private_room_autojoin_allowed,
)
from gbop_voice_web.private_room_cleanup import PrivateRoomCleanup
from gbop_voice_web.private_room_reuse import select_private_room, PrivateRoomAccessError
from gbop_voice_web.command_feedback import (
    DiscordCooldown, acknowledge_private_meeting, is_discord_rate_limit,
    report_command_error, run_private_meeting,
)
from db_compat import db
from gbop_voice_web.member_access import MEMBER_ACCESS_UNAVAILABLE, member_access_error
from gbop_voice_web.owner_broadcast import (
    AUDIENCE_LABELS, PREVIEW_SECONDS, build_draft, owner_message, parse_selection,
    read_broadcast_image,
)
from gbop_voice_web import readiness_announcement
from gbop_voice_web.checkin_routing import save_checkin_reply
from gbop_voice_web.no_trade_checkins import (
    no_trade_acknowledgment, record_reason_prompt, save_no_trade_reason,
)
from gbop_voice_web.voice_policy import build_voice_instructions
from gbop_voice_web.journal_coach import COACH_PROMPT, COACH_TOOLS, COACH_NAMES, coach_tool, init_coach
from gbop_voice_web.member_intelligence import (
    INTELLIGENCE_PROMPT,
    INTELLIGENCE_TOOLS,
    INTELLIGENCE_NAMES,
    intelligence_tool,
    init_intelligence,
    intelligence_context,
    build_pre_shift_message,
    append_shift_news,
    ingest_checkin_by_id,
    get_member_plan,
)
from gbop_voice_web.trade_photos import (PHOTO_PROMPT, PHOTO_TOOLS, PHOTO_NAMES,
    MAX_IMAGE_BYTES, save_upload, photo_tool)
from gbop_voice_web.market_data import MARKET_TOOLS, MARKET_NAMES, MARKET_PROMPT, market_clock, market_tool, init_market
from gbop_voice_web.trade_assist import (
    TRADE_ASSIST_PROMPT,
    TRADE_ASSIST_TOOLS,
    TRADE_ASSIST_NAMES,
    trade_assist_tool,
    trade_assist_context,
)
from gbop_voice_web.deletion import delete_trade_records
from gbop_voice_web.journal_numbers import journal_number, journal_record_id
from gbop_voice_web.trade_numbers import trade_number, trade_record_id, TRADE_NUMBERING_PROMPT
from gbop_voice_web.gtop_protocol import (
    CANONICAL_KNOWLEDGE, infer_tier as ai_infer_tier,
    classification_warning, tier_used_r,
)
from gbop_voice_web.risk_profiles import (
    get_profile,
    save_profile,
    tier_limit as member_tier_limit,
    profile_context,
)
from gbop_voice_web.snapshots import (
    collect_snapshot,
    daily_period,
    weekly_period,
    shift_period,
    format_reflections,
    format_market_context,
    format_coverage,
    format_no_trade_checkins,
    format_comparison,
    format_profit_factor as snapshot_profit_factor,
    format_percent as snapshot_percent,
    format_r as snapshot_r,
    format_trade_breakdown,
    format_execution_breakdown,
)
from gbop_voice_web.forex_news import (
    FF_NEWS_LEAD_MINUTES,
    due_high_impact_events,
    event_delivery_key,
    format_pre_shift_news,
    format_red_folder_alert,
    get_high_impact_events,
)
from gbop_voice_web.forex_news import get_calendar_snapshot
from gbop_voice_web.news_recall import (
    NEWS_TOOLS, NEWS_PROMPT, economic_news_tool, owner_shift_calendar, calendar_excerpt,
)
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import discord
from discord.ext import voice_recv
from discord import app_commands
from dotenv import load_dotenv
from openai import OpenAI
import websockets

# -------------------------------------------------
# GBOP DISCORD RECEIVE REPAIR V3
# Pinned discord.py 2.7.1 + porgeeratad voice_recv:
# keep a single bad/DAVE-transition Opus packet from
# killing the entire Discord receive listener.
# -------------------------------------------------
from discord.ext.voice_recv import opus as gbop_recv_opus
import davey

GBOP_RX_STATS = {
    "decoded": 0,
    "opus_errors": 0,
    "concealed": 0,
    "dave_errors": 0,
    "dave_wait": 0,
    "unknown_sender": 0,
    "dave_decrypted": 0,
    "plain": 0,
    "padded": 0,
    "padding_errors": 0,
}


def _gbop_rx_note(decoder, reason):
    tick = time.monotonic()
    if tick - getattr(decoder, "_gbop_last_error", 0.0) >= 5.0:
        decoder._gbop_last_error = tick
        state = getattr(decoder.sink.voice_client, "_connection", None)
        session = getattr(state, "dave_session", None)
        print(
            "[GBOP-RX]",
            reason,
            "ssrc=",
            decoder.ssrc,
            "protocol=",
            getattr(state, "dave_protocol_version", None),
            "ready=",
            bool(session and session.ready),
            "sender_known=",
            decoder._cached_id is not None,
            "totals=",
            dict(GBOP_RX_STATS),
        )


def _gbop_rtp_payload(packet):
    """Remove RTP padding after transport decrypt, before DAVE/Opus.

    The pinned voice_recv reader removes the nonce/extension but leaves RTP
    padding intact. RFC 3550 section 5.1 makes the final byte the padding count
    (including itself), only when the header's P bit is set. Never inspect an
    unflagged frame's tail or fall back to unauthenticated audio on failure.
    """
    payload = bytes(packet.decrypted_data or b"")
    if getattr(packet, "padding", False):
        if not payload or not 0 < payload[-1] <= len(payload):
            raise ValueError("Invalid RTP padding count")
        payload = payload[:-payload[-1]]
        GBOP_RX_STATS["padded"] += 1
    return payload


def _gbop_process_packet(self, packet):
    member = self._get_cached_member()
    if member is None:
        self._cached_id = self.sink.voice_client._get_id_from_ssrc(self.ssrc)
        member = self._get_cached_member()

    try:
        payload = _gbop_rtp_payload(packet) if packet else None
    except ValueError:
        GBOP_RX_STATS["padding_errors"] += 1
        _gbop_rx_note(self, "Invalid RTP padding; frame concealed")
        payload = None
    usable = bool(packet and payload)

    if usable and payload != b"\xf8\xff\xfe":
        state = getattr(self.sink.voice_client, "_connection", None)
        session = getattr(state, "dave_session", None)
        protocol = getattr(state, "dave_protocol_version", 0)

        if protocol:
            if session is None or not session.ready:
                GBOP_RX_STATS["dave_wait"] += 1
                _gbop_rx_note(self, "Waiting for DAVE keys")
                usable = False
            elif self._cached_id is None:
                GBOP_RX_STATS["unknown_sender"] += 1
                _gbop_rx_note(self, "Waiting for sender mapping")
                usable = False
            else:
                try:
                    payload = bytes(
                        session.decrypt(
                            int(self._cached_id),
                            davey.MediaType.audio,
                            payload,
                        )
                    )
                    usable = bool(payload)
                    GBOP_RX_STATS["dave_decrypted"] += 1
                except Exception as exc:
                    GBOP_RX_STATS["dave_errors"] += 1
                    _gbop_rx_note(
                        self,
                        "DAVE decrypt failed: " + type(exc).__name__,
                    )
                    usable = False
        else:
            GBOP_RX_STATS["plain"] += 1

    pcm = b""
    try:
        if self.sink.wants_opus():
            if not usable:
                return None
            packet.decrypted_data = payload
        elif usable:
            try:
                pcm = self._decoder.decode(payload, fec=False)
                GBOP_RX_STATS["decoded"] += 1
            except discord.opus.OpusError:
                GBOP_RX_STATS["opus_errors"] += 1
                _gbop_rx_note(
                    self,
                    "Opus decode failed after receive processing",
                )
                # Conceal one bad 20 ms frame with silence instead of
                # allowing the receiver thread/listener to die.
                pcm = bytes(3840)
                GBOP_RX_STATS["concealed"] += 1
        else:
            pcm = bytes(3840)
            GBOP_RX_STATS["concealed"] += 1

        return gbop_recv_opus.VoiceData(packet, member, pcm=pcm)
    finally:
        if packet is not None:
            self._last_seq = packet.sequence
            self._last_ts = packet.timestamp


gbop_recv_opus.PacketDecoder._process_packet = _gbop_process_packet
logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)
logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)
print("[GBOP-RT] receive repair v3 installed; discord.py", discord.__version__)

load_dotenv()

# Render captures stdout; flush each line so startup progress is visible.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)
logger = logging.getLogger("gbop")

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GTOP_GUILD_ID = int(os.getenv("GTOP_GUILD_ID"))
GTOP_OWNER_USER_ID = int(os.getenv("GTOP_OWNER_USER_ID"))
GTOP_MEMBER_ROLE_ID = int(os.getenv("GTOP_MEMBER_ROLE_ID"))

_admin_role = os.getenv("GTOP_ADMIN_ROLE_ID", "").strip()
GTOP_ADMIN_ROLE_ID = int(_admin_role) if _admin_role else None

if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing from .env")

GUILD = discord.Object(id=GTOP_GUILD_ID)
DB_PATH = "Supabase PostgreSQL"
GBOP_LOCAL_TZ = ZoneInfo("America/Bogota")
GBOP_EASTERN_TZ = ZoneInfo("America/New_York")
GBOP_CHECKIN_TASK = None
GBOP_CHECKIN_PROMPT = (
    "Post-shift check-in — share a brief or fuller reflection in your own words. "
    "You might cover your trading plan and personal risk protocol, "
    "whether your trades met your own A+ setup criteria, "
    "and how you handled boredom, FOMO, revenge trading, or unnecessary entries. "
    "Include any patterns you noticed or adjustments for your next shift. "
    "There is no sentence limit."
)
GBOP_CHECKIN_REPLY_HINT = (
    "\n\nTo save this check-in within 24 hours, use Discord Reply on this message "
    "or start your answer with `Check-in:`. Other questions and requests remain "
    "normal conversations."
)

intents = discord.Intents.default()
intents.members = True

client = discord.Client(intents=intents)


class GBOPCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction):
        from gbop_voice_web.member_access import maintenance_access_error
        denial = maintenance_access_error(interaction.user.id, GTOP_OWNER_USER_ID)
        if denial:
            await interaction.response.send_message(denial, ephemeral=True)
            return False
        return True


tree = GBOPCommandTree(client)
# A helper is a separate Discord bot identity, sharing this process and database.
# Never reuse the primary token: that would compete for the same voice connection.
GBOP_VOICE_HELPER_TOKEN = os.getenv("GBOP_VOICE_HELPER_TOKEN", "").strip()
GBOP_VOICE_CLIENTS = [client]
if GBOP_VOICE_HELPER_TOKEN:
    if GBOP_VOICE_HELPER_TOKEN == DISCORD_TOKEN:
        logging.error("GBOP second voice slot disabled: helper must use a distinct bot identity.")
        GBOP_VOICE_HELPER_TOKEN = ""
    else:
        GBOP_VOICE_CLIENTS.append(discord.Client(intents=intents))


def gbop_voice_connections(guild_id):
    return [guild.voice_client for bot in GBOP_VOICE_CLIENTS
            if (guild := bot.get_guild(guild_id)) is not None and guild.voice_client is not None]


def gbop_member_voice_client(member):
    return next((vc for vc in gbop_voice_connections(member.guild.id)
                 if in_voice_channel(member, vc)), None)


# -----------------------------
# DATABASE
# -----------------------------




def now():
    return datetime.now(timezone.utc).isoformat()


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                display_name TEXT,
                activated INTEGER NOT NULL DEFAULT 0,
                leadership_ack INTEGER NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)


def ensure_member_record(member: discord.Member):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM members WHERE guild_id=? AND user_id=?",
            (GTOP_GUILD_ID, member.id)
        ).fetchone()

        if row is None:
            stamp = now()
            conn.execute("""
                INSERT INTO members (
                    guild_id, user_id, username, display_name,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                GTOP_GUILD_ID,
                member.id,
                str(member),
                member.display_name,
                stamp,
                stamp
            ))
        else:
            # updated_at is the activation/revocation revision; routine profile
            # refresh must not invalidate a verified market conversation.
            conn.execute("""
                UPDATE members
                SET username=?, display_name=?
                WHERE guild_id=? AND user_id=?
            """, (
                str(member),
                member.display_name,
                GTOP_GUILD_ID,
                member.id
            ))


def get_member_record(user_id: int):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM members WHERE guild_id=? AND user_id=?",
            (GTOP_GUILD_ID, user_id)
        ).fetchone()


# -----------------------------
# ACCESS CONTROL
# -----------------------------

def role_ids(member):
    return {role.id for role in getattr(member, "roles", [])}


def is_owner(member):
    return member.id == GTOP_OWNER_USER_ID


def is_admin(member):
    if is_owner(member):
        return True

    if GTOP_ADMIN_ROLE_ID is None:
        return False

    return GTOP_ADMIN_ROLE_ID in role_ids(member)


def has_member_role(member):
    return GTOP_MEMBER_ROLE_ID in role_ids(member)


async def require_member(interaction: discord.Interaction):
    member = interaction.user
    from gbop_voice_web.member_access import maintenance_access_error
    denial = maintenance_access_error(member.id, GTOP_OWNER_USER_ID)
    if denial:
        await interaction.response.send_message(denial, ephemeral=True)
        return False

    if not isinstance(member, discord.Member):
        await interaction.response.send_message(
            "GBOP commands must be used inside the G.T.O.P server.",
            ephemeral=True
        )
        return False

    ensure_member_record(member)

    if is_owner(member):
        return True

    if not has_member_role(member):
        await interaction.response.send_message(
            "❌ You do not currently have the GTOP member role required to use GBOP.",
            ephemeral=True
        )
        return False

    record = get_member_record(member.id)

    if record["revoked"]:
        await interaction.response.send_message(
            "⛔ Your GBOP access is currently revoked.",
            ephemeral=True
        )
        return False

    if not record["activated"] or not record["leadership_ack"]:
        await interaction.response.send_message(
            "You need to activate your GBOP profile first.\nUse `/activate agree:true`.",
            ephemeral=True
        )
        return False

    return True


async def require_admin(interaction: discord.Interaction):
    member = interaction.user

    if not isinstance(member, discord.Member) or not is_admin(member):
        await interaction.response.send_message(
            "⛔ GTOP leadership access required.",
            ephemeral=True
        )
        return False

    return True



# -----------------------------
# JOURNAL V1
# -----------------------------

def init_journal_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS journals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                description TEXT NOT NULL,
                rule_adherence TEXT,
                result_r REAL,
                study_note TEXT,
                created_at TEXT NOT NULL
            )
        """)


def format_r(value):
    if value is None:
        return "Not specified"
    return f"{float(value):+.2f}R"


# JOURNAL MODAL V2

class JournalModal(discord.ui.Modal, title="GBOP Trade Journal"):

    description = discord.ui.TextInput(
        label="Trade / Session Summary",
        placeholder="Asset, play, what happened, entry/management...",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1000
    )

    rule_adherence = discord.ui.TextInput(
        label="Rule Adherence",
        placeholder="Followed / Partial deviation / Violated",
        required=True,
        max_length=100
    )

    result_r = discord.ui.TextInput(
        label="Result in R",
        placeholder="Example: +2.50, -0.25, 0",
        required=False,
        max_length=20
    )

    study_note = discord.ui.TextInput(
        label="Study Note",
        placeholder="One pattern to preserve and one adjustment for next time.",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=600
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_member(interaction):
            return

        raw_result = str(self.result_r).strip()
        result_value = None

        if raw_result:
            cleaned = raw_result.upper().replace("R", "").strip()

            try:
                result_value = float(cleaned)
            except ValueError:
                await interaction.response.send_message(
                    "❌ Result in R must look like `+2.5`, `-0.25`, or `0`.",
                    ephemeral=True
                )
                return

        from gbop_voice_web.journal_coach import coach_tool
        saved = coach_tool(db, GTOP_GUILD_ID, interaction.user.id, 'save_journal_entry', {
            'description': str(self.description).strip(),
            'rule_adherence': str(self.rule_adherence).strip(),
            'result_r': result_value, 'study_note': str(self.study_note).strip(),
            'metadata_json': '{"kind":"trade"}',
        })
        if not saved.get('ok'):
            await interaction.response.send_message(saved.get('error', 'Journal could not be saved.'), ephemeral=True)
            return
        await interaction.response.send_message(
            f"📓 **Trade #{saved['trade_number']} saved to your journal.**\n"
            f"Result: **{format_r(result_value)}**\n"
            f"Rule Adherence: **{self.rule_adherence}**\n"
            f"Study Note: {self.study_note}", ephemeral=True)



@tree.command(
    name="journal",
    description="View your recent private GTOP journal entries.",
    guild=GUILD,
)
@app_commands.describe(limit="Number of recent entries to show, 1-10")
async def journal(
    interaction: discord.Interaction,
    limit: int = 5
):
    if not await require_member(interaction):
        return

    limit = max(1, min(limit, 10))

    from gbop_voice_web.journal_recall import history, messages
    result = history(db, GTOP_GUILD_ID, interaction.user.id, {'limit': limit})
    if not result['journals']:
        await interaction.response.send_message("You do not have any journal entries yet.", ephemeral=True)
        return
    await interaction.response.send_message("\n\n".join(messages(result))[:1900], ephemeral=True)


@tree.command(
    name="checkin",
    description="Start a concise post-shift GTOP check-in by private DM.",
    guild=GUILD,
)
async def checkin(interaction: discord.Interaction):
    if not await require_member(interaction):
        return

    try:
        await interaction.user.send(
            "**GBOP Post-Shift Check-In**\n\n" + GBOP_CHECKIN_PROMPT
        )
    except discord.Forbidden:
        await interaction.response.send_message(
            "I couldn't DM you. Please enable server-member DMs, then run `/checkin` again.",
            ephemeral=True,
        )
        return

    await interaction.response.send_message(
        "Check-in sent to your Discord DMs.",
        ephemeral=True,
    )


async def _current_owner_message_member(user_id):
    """Resolve a server-member DM recipient without requiring or granting GBOP access."""
    if type(user_id) is not int or not 0 < user_id < 2**64:
        return None
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None or guild.id != GTOP_GUILD_ID:
        return None
    try:
        # Always refresh from Discord, never a cached user or stored profile.
        member = await guild.fetch_member(user_id)
        if (member.id != user_id or member.guild.id != GTOP_GUILD_ID
                or member.bot is not False):
            return None
        return member
    except Exception:
        logger.warning('GBOP owner-message membership unavailable user=%s', user_id)
        return None


async def _resolve_owner_broadcast_draft(text, audience, selected_ids, image=None):
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None or guild.id != GTOP_GUILD_ID:
        raise ValueError('The G.T.O.P server is unavailable. Please try again later.')
    eligible = []
    if audience == 'selected':
        for user_id in selected_ids:
            member = await _current_owner_message_member(user_id)
            if member is not None:
                eligible.append(member)
    else:
        # A fresh complete guild listing avoids silently treating a partial
        # gateway cache or stored former-member profiles as the whole audience.
        try:
            async for member in guild.fetch_members(limit=None):
                if audience == 'all_server_members':
                    if (member.guild.id != GTOP_GUILD_ID or type(member.id) is not int
                            or not 0 < member.id < 2**64 or type(member.bot) is not bool):
                        raise ValueError('Invalid server member in listing')
                    if not member.bot:
                        eligible.append(member)
                    continue
                if member.bot or not (has_member_role(member) or is_owner(member)):
                    continue
                error = await asyncio.to_thread(
                    member_access_error, db, GTOP_GUILD_ID, member.id, GTOP_OWNER_USER_ID,
                )
                if error == MEMBER_ACCESS_UNAVAILABLE:
                    raise ValueError('Member access lookup unavailable')
                if not error:
                    eligible.append(member)
        except Exception:
            logger.warning('GBOP owner-message recipient list unavailable')
            raise ValueError('The complete current member list could not be verified. Nothing was sent.') from None
    return build_draft(GTOP_OWNER_USER_ID, GTOP_GUILD_ID, text, audience, selected_ids, eligible, image)


async def _send_owner_broadcast(draft):
    """Never expand a confirmed audience; fail closed at every recipient."""
    if getattr(draft, 'campaign', None) is not None:
        return await _send_readiness_broadcast(draft)
    sent = unconfirmed = skipped = 0
    if (draft.owner_id != GTOP_OWNER_USER_ID or draft.guild_id != GTOP_GUILD_ID
            or draft.audience not in AUDIENCE_LABELS):
        return 0, 0, len(draft.recipients)
    for recipient in draft.recipients:
        if draft.audience in ('selected', 'all_server_members'):
            member = await _current_owner_message_member(recipient.user_id)
        else:
            member = await _authorized_scheduled_member(recipient.user_id)
        if member is None:
            skipped += 1
            continue
        file = None
        try:
            file = draft.image.to_file() if draft.image else None
            await member.send(draft.message, allowed_mentions=discord.AllowedMentions.none(),
                              **({'file': file} if file else {}))
            sent += 1
        except Exception:
            # Do not retry an ambiguous transport failure and risk a duplicate.
            unconfirmed += 1
            logger.warning('GBOP owner-message delivery unconfirmed user=%s', recipient.user_id)
        finally:
            if file is not None:
                file.close()
                file.fp.close()
    return sent, unconfirmed, skipped


async def _readiness_authorized_member(user_id):
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None or guild.id != GTOP_GUILD_ID:
        raise ValueError('GBOP guild unavailable')
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        return False
    if (member.id != user_id or member.guild.id != GTOP_GUILD_ID or member.bot is not False
            or not (has_member_role(member) or is_owner(member))):
        return False
    error = await asyncio.to_thread(member_access_error, db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID)
    if error == MEMBER_ACCESS_UNAVAILABLE:
        raise ValueError('GBOP access unavailable')
    return not error


async def _send_readiness_broadcast(draft):
    if (draft.owner_id != GTOP_OWNER_USER_ID or draft.guild_id != GTOP_GUILD_ID
            or not client.is_ready() or client.user is None):
        return readiness_announcement.Result(unavailable=True)
    sender = readiness_announcement.SingleAttemptDM(
        DISCORD_TOKEN, client.user.id, authorize=_readiness_authorized_member)
    try:
        return await readiness_announcement.deliver(
            db, draft, _readiness_authorized_member, sender, logger=logger)
    finally:
        try:
            await asyncio.wait_for(sender.close(), timeout=5)
        except Exception:
            logger.warning('GBOP readiness transport cleanup failed; no delivery retry')


class OwnerBroadcastView(discord.ui.View):
    def __init__(self, draft):
        super().__init__(timeout=PREVIEW_SECONDS)
        self.draft = draft
        self.expires_at = time.monotonic() + PREVIEW_SECONDS
        self.page_index = 0
        self.seen_pages = {0}
        self.state = 'pending'
        self.preview_message = None
        self.lock = asyncio.Lock()
        self._sync_buttons()

    def _sync_buttons(self):
        self.previous_page.disabled = self.page_index == 0
        self.next_page.disabled = self.page_index == self.draft.page_count - 1
        self.confirm_send.disabled = len(self.seen_pages) != self.draft.page_count

    def preview_embed(self):
        lines = []
        for recipient in self.draft.page(self.page_index):
            name = ' '.join(recipient.name.split())[:80]
            name = discord.utils.escape_markdown(name)
            lines.append(f'{name} — `{recipient.user_id}`')
        server_audience = self.draft.audience in ('selected', 'all_server_members')
        selected_notice = ('Recipients do not need GBOP access to receive this message. '
                           'Sending does not grant GBOP access.\n' if server_audience else '')
        embed = discord.Embed(
            title=f'Preview only · {len(self.draft.recipients)} recipient(s)',
            description=(f'**{AUDIENCE_LABELS[self.draft.audience]}**\n'
                         + (f'{self.draft.excluded_count} selected member(s) excluded.\n' if self.draft.excluded_count else '')
                         + selected_notice
                         + '\n'.join(lines)),
        )
        skip_notice = ('departed or unverified server members are skipped.' if server_audience
                       else 'members who lose GBOP access are skipped.')
        embed.set_footer(text=(f'Recipients page {self.page_index + 1}/{self.draft.page_count}. '
            'Review every page, then Confirm send. Expires in 10 minutes. '
            f'New members are not added; {skip_notice}'))
        if self.draft.campaign:
            embed.add_field(name='One-time readiness announcement', value=(
                'This announcement uses the reviewed audience once. Previous or uncertain '
                'deliveries will not be resent, even if the process is interrupted.'), inline=False)
        if self.draft.image:
            embed.add_field(name='Image included', value=self.draft.image.filename, inline=False)
            if not self.draft.image.spoiler:
                embed.set_image(url=f'attachment://{self.draft.image.filename}')
        return embed

    async def interaction_check(self, interaction: discord.Interaction):
        if (not is_owner(interaction.user) or interaction.user.id != self.draft.owner_id
                or interaction.guild_id != self.draft.guild_id
                or self.draft.guild_id != GTOP_GUILD_ID):
            await interaction.response.send_message(
                'Only the GBOP owner can use this preview in the G.T.O.P server.', ephemeral=True,
            )
            return False
        return True

    async def _pending(self, interaction):
        if not await self.interaction_check(interaction):
            return False
        if self.state != 'pending':
            await interaction.response.send_message(
                'This preview is already closed or sending. It cannot be sent again.', ephemeral=True,
            )
            return False
        if time.monotonic() >= self.expires_at:
            self.state = 'expired'
            self.stop()
            await interaction.response.edit_message(
                content='This preview expired. Run /gbopmessage again. Nothing was sent.', embed=None, view=None,
            )
            return False
        return True

    async def _turn_page(self, interaction, offset):
        async with self.lock:
            if not await self._pending(interaction):
                return
            old_index, old_seen = self.page_index, self.seen_pages.copy()
            self.page_index = max(0, min(self.draft.page_count - 1, self.page_index + offset))
            self.seen_pages.add(self.page_index)
            self._sync_buttons()
            try:
                await interaction.response.edit_message(
                    content=self.draft.message, embed=self.preview_embed(), view=self,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                self.page_index, self.seen_pages = old_index, old_seen
                self._sync_buttons()
                raise

    @discord.ui.button(label='Previous recipients', style=discord.ButtonStyle.secondary)
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._turn_page(interaction, -1)

    @discord.ui.button(label='Next recipients', style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._turn_page(interaction, 1)

    @discord.ui.button(label='Confirm send', style=discord.ButtonStyle.danger)
    async def confirm_send(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.lock:
            if not await self._pending(interaction):
                return
            if len(self.seen_pages) != self.draft.page_count:
                await interaction.response.send_message('Review every recipient page before sending.', ephemeral=True)
                return
            # Consume confirmation before the first await that can lead to a DM.
            # Duplicate clicks and errors cannot resume this draft.
            self.state = 'sending'
            self.stop()
            await interaction.response.edit_message(
                content='Sending the exact message to the reviewed recipients…', embed=None, view=None,
            )
        result = await _send_owner_broadcast(self.draft)
        self.state = 'finished'
        if self.draft.campaign:
            await interaction.followup.send(result.summary(), ephemeral=True)
            return
        sent, unconfirmed, skipped = result
        await interaction.followup.send(
            f'GBOP message delivered to **{sent}** member(s). '
            f'{unconfirmed} delivery attempt(s) could not be confirmed; GBOP did not retry after a delivery error. '
            f'{skipped} recipient(s) were skipped because current recipient eligibility could not be verified.',
            ephemeral=True,
        )

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary)
    async def cancel_send(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.lock:
            if not await self._pending(interaction):
                return
            self.state = 'cancelled'
            self.stop()
            await interaction.response.edit_message(
                content='GBOP message cancelled. Nothing was sent.', embed=None, view=None,
            )

    async def on_timeout(self):
        async with self.lock:
            if self.state == 'pending':
                self.state = 'expired'
                if self.preview_message is not None:
                    try:
                        await self.preview_message.edit(
                            content='This preview expired. Run /gbopmessage again. Nothing was sent.',
                            embed=None, view=None,
                        )
                    except Exception:
                        logger.warning('GBOP owner-message expired preview could not be updated')


class OwnerBroadcastDMPreview(OwnerBroadcastView):
    """The same confirmed delivery, bound to the owner's private composer."""
    def __init__(self, draft, channel_id, expires_at):
        super().__init__(draft)
        self.channel_id = channel_id
        self.expires_at = expires_at
        self.timeout = max(0.01, expires_at - time.monotonic())

    async def interaction_check(self, interaction: discord.Interaction):
        if (not is_owner(interaction.user) or interaction.user.id != self.draft.owner_id
                or self.draft.guild_id != GTOP_GUILD_ID or interaction.guild_id is not None
                or interaction.channel_id != self.channel_id):
            await interaction.response.send_message('Only the owner can use this private preview.', ephemeral=True)
            return False
        return True


OWNER_MESSAGE_CAPTURES = {}


class OwnerBroadcastDMCapture(discord.ui.View):
    """Consume one ordinary DM only after the owner explicitly opens a composer."""
    def __init__(self, wizard, channel_id):
        super().__init__(timeout=max(0.01, wizard.expires_at - time.monotonic()))
        self.owner_id = wizard.owner_id
        self.channel_id = channel_id
        self.audience = wizard.audience
        self.selected_ids = wizard.selected_ids
        self.image = wizard.image
        self.expires_at = wizard.expires_at
        self.lock = asyncio.Lock()
        self.state = 'waiting'
        self.prompt = None

    def finish(self, state):
        self.state = state
        if OWNER_MESSAGE_CAPTURES.get(self.owner_id) is self:
            OWNER_MESSAGE_CAPTURES.pop(self.owner_id)
        self.stop()

    async def update_prompt(self, text):
        if self.prompt is not None:
            try:
                await self.prompt.edit(content=text, view=None)
            except Exception:
                logger.warning('GBOP private message composer could not be updated')

    @discord.ui.button(label='Cancel message', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.lock:
            if (not is_owner(interaction.user) or interaction.user.id != self.owner_id
                    or interaction.guild_id is not None or interaction.channel_id != self.channel_id):
                await interaction.response.send_message('Only the owner can cancel this composer.', ephemeral=True)
                return
            if self.state != 'waiting':
                await interaction.response.send_message('This composer is already closed.', ephemeral=True)
                return
            self.finish('cancelled')
            await interaction.response.edit_message(content='GBOP message cancelled. Nothing was sent.', view=None)

    async def consume(self, message):
        async with self.lock:
            # A second message already routed here must not become a journal entry.
            if self.state != 'waiting':
                await message.reply('Use the latest preview, or start a new /gbopmessage.',
                                    allowed_mentions=discord.AllowedMentions.none())
                return
            if time.monotonic() >= self.expires_at:
                self.finish('expired')
                await message.reply('This composer expired. Run /gbopmessage again. Nothing was sent.')
                return
            if not message.attachments and message.content.strip().lower() in ('cancel', 'never mind', 'nevermind'):
                self.finish('cancelled')
                await self.update_prompt('GBOP message cancelled. Nothing was sent.')
                return
            try:
                if len(message.attachments) > 1:
                    raise ValueError('Paste one image or GIF at a time, with an optional caption. Nothing was sent.')
                image = await read_broadcast_image(message.attachments[0]) if message.attachments else self.image
                # Discord's GIF picker posts a URL. Preserve it verbatim for Discord
                # to render; do not fetch arbitrary URLs or flatten animated uploads.
                text = message.content or ''
                owner_message(text, image)
                draft = await _resolve_owner_broadcast_draft(text, self.audience, self.selected_ids, image)
                if self.state != 'waiting' or OWNER_MESSAGE_CAPTURES.get(self.owner_id) is not self:
                    await message.reply('This composer was replaced. Use the latest private composer. Nothing was sent.')
                    return
                if time.monotonic() >= self.expires_at:
                    self.finish('expired')
                    raise ValueError('This composer expired. Run /gbopmessage again. Nothing was sent.')
                preview = OwnerBroadcastDMPreview(draft, self.channel_id, self.expires_at)
                try:
                    preview.preview_message = await message.reply(
                        draft.message, embed=preview.preview_embed(), view=preview,
                        allowed_mentions=discord.AllowedMentions.none(),
                        **({'file': image.to_file()} if image else {}),
                    )
                except Exception:
                    # A failed acknowledgement might still have reached Discord.
                    preview.state = 'closed'
                    preview.stop()
                    self.finish('closed')
                    raise
            except Exception as exc:
                error = str(exc) if isinstance(exc, ValueError) else 'The preview could not be prepared. Run /gbopmessage again. Nothing was sent.'
                await message.reply(error, allowed_mentions=discord.AllowedMentions.none())
                return
            self.finish('preview')
            await self.update_prompt('Your message is ready below. Review the recipients, then press Confirm send.')

    async def on_timeout(self):
        async with self.lock:
            if self.state == 'waiting':
                self.finish('expired')
                await self.update_prompt('This composer expired. Run /gbopmessage again. Nothing was sent.')


async def _consume_owner_message_capture(message):
    if message.guild is not None or not is_owner(message.author):
        return False
    capture = OWNER_MESSAGE_CAPTURES.get(message.author.id)
    if capture is None or message.channel.id != capture.channel_id:
        return False
    await capture.consume(message)
    return True


class OwnerBroadcastMemberPicker(discord.ui.View):
    """Choose server users without depending on text mention suggestions."""
    def __init__(self, text, audience, image=None):
        super().__init__(timeout=PREVIEW_SECONDS)
        self.text = text
        self.audience = audience
        self.image = image
        self.owner_id = GTOP_OWNER_USER_ID
        self.guild_id = GTOP_GUILD_ID
        self.expires_at = time.monotonic() + PREVIEW_SECONDS
        self.state = 'pending'
        self.preview_message = None
        self.lock = asyncio.Lock()

    def picker_embed(self):
        notice = ('Choose current human server members with or without GBOP access.'
                  if self.audience == 'selected' else
                  'Choose currently eligible GBOP members to exclude from the audience.')
        return discord.Embed(
            title='Choose members · nothing sent',
            description=(f'**{AUDIENCE_LABELS[self.audience]}**\n{notice}\n'
                         'Search and select up to 25 people below. Completing your selection opens '
                         'the exact recipient preview; sending still requires Confirm send.\n'
                         'For more than 25 people, cancel and provide exact user IDs in members. '
                         'This picker expires in 10 minutes.'),
        )

    async def interaction_check(self, interaction: discord.Interaction):
        if (not is_owner(interaction.user) or interaction.user.id != self.owner_id
                or interaction.guild_id != self.guild_id or self.guild_id != GTOP_GUILD_ID):
            await interaction.response.send_message(
                'Only the GBOP owner can choose recipients in the G.T.O.P server.', ephemeral=True,
            )
            return False
        return True

    async def _pending(self, interaction):
        if not await self.interaction_check(interaction):
            return False
        if self.state != 'pending':
            await interaction.response.send_message(
                'This picker is already closed. Use the preview or run /gbopmessage again.', ephemeral=True,
            )
            return False
        if time.monotonic() >= self.expires_at:
            self.state = 'expired'
            self.stop()
            await interaction.response.edit_message(
                content='This picker expired. Run /gbopmessage again. Nothing was sent.', embed=None, view=None,
            )
            return False
        return True

    @discord.ui.select(
        cls=discord.ui.UserSelect, placeholder='Search server members (any role)', min_values=1, max_values=25,
    )
    async def choose_members(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        async with self.lock:
            if not await self._pending(interaction):
                return
            ids = tuple(user.id for user in select.values)
            if (not 1 <= len(ids) <= 25
                    or any(type(user_id) is not int or not 0 < user_id < 2**64 for user_id in ids)):
                await interaction.response.send_message('Choose between 1 and 25 server users.', ephemeral=True)
                return
            # Defer the component update before fresh Discord membership lookups.
            # The resolver verifies humans/current membership and never grants access.
            await interaction.response.defer(ephemeral=True, thinking=False)
            try:
                draft = await _resolve_owner_broadcast_draft(self.text, self.audience, ids, self.image)
            except ValueError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)
                return
            if time.monotonic() >= self.expires_at:
                self.state = 'expired'
                self.stop()
                await interaction.edit_original_response(
                    content='This picker expired. Run /gbopmessage again. Nothing was sent.', embed=None, view=None,
                )
                return
            # Consume this picker before publishing a single immutable preview.
            self.state = 'previewed'
            self.stop()
            view = OwnerBroadcastView(draft)
            try:
                view.preview_message = await interaction.edit_original_response(
                    content=draft.message, embed=view.preview_embed(), view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                view.stop()
                raise

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary)
    async def cancel_selection(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.lock:
            if not await self._pending(interaction):
                return
            self.state = 'cancelled'
            self.stop()
            await interaction.response.edit_message(
                content='GBOP message cancelled. Nothing was sent.', embed=None, view=None,
            )

    async def on_timeout(self):
        async with self.lock:
            if self.state == 'pending':
                self.state = 'expired'
                if self.preview_message is not None:
                    try:
                        await self.preview_message.edit(
                            content='This picker expired. Run /gbopmessage again. Nothing was sent.',
                            embed=None, view=None,
                        )
                    except Exception:
                        logger.warning('GBOP owner-message expired picker could not be updated')


class OwnerBroadcastWizard:
    """One private, expiring draft. Navigation invalidates all older controls."""
    def __init__(self, audience='all', selected_ids=(), stage='audience', image=None):
        self.owner_id = GTOP_OWNER_USER_ID
        self.guild_id = GTOP_GUILD_ID
        self.audience = audience
        self.selected_ids = tuple(selected_ids)
        self.text = ''
        self.image = image
        self.stage = stage
        self.revision = 0
        self.modal_token = 0
        self.expires_at = time.monotonic() + PREVIEW_SECONDS
        self.lock = asyncio.Lock()
        self.current_view = None
        self.preview_message = None
        self.closed = False

    async def reply(self, interaction, text):
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    async def check(self, interaction, revision, modal_token=None):
        if (not is_owner(interaction.user) or interaction.user.id != self.owner_id
                or interaction.guild_id != self.guild_id or self.guild_id != GTOP_GUILD_ID):
            await self.reply(interaction, 'Only the GBOP owner can use this draft in the G.T.O.P server.')
            return False
        if self.closed or revision != self.revision or (
                modal_token is not None and modal_token != self.modal_token):
            await self.reply(interaction, 'This step is closed or has been replaced. Use the latest draft or run /gbopmessage again.')
            return False
        if time.monotonic() >= self.expires_at:
            await self.close(interaction, 'This draft expired. Run /gbopmessage again. Nothing was sent.')
            return False
        return True

    def replace(self, stage):
        if self.current_view is not None:
            self.current_view.stop()
        self.revision += 1
        self.modal_token += 1
        self.stage = stage
        self.current_view = OwnerBroadcastSetupView(self)
        return self.current_view

    async def show(self, interaction, stage, *, deferred=False):
        view = self.replace(stage)
        edit = interaction.edit_original_response if deferred else interaction.response.edit_message
        try:
            result = await edit(content=None, embed=view.setup_embed(), view=view,
                                allowed_mentions=discord.AllowedMentions.none())
            if deferred:
                self.preview_message = result
        except Exception:
            self.closed = True
            view.stop()
            raise

    async def close(self, interaction, text):
        self.closed = True
        self.revision += 1
        self.modal_token += 1
        if self.current_view is not None:
            self.current_view.stop()
        edit = interaction.edit_original_response if interaction.response.is_done() else interaction.response.edit_message
        await edit(content=text, embed=None, view=None)

    async def expire(self, revision):
        async with self.lock:
            if (self.closed or revision != self.revision
                    or self.stage == 'preview' and self.current_view.state != 'pending'):
                return
            self.closed = True
            self.revision += 1
            self.modal_token += 1
            if self.current_view is not None:
                self.current_view.stop()
            if self.preview_message is not None:
                try:
                    await self.preview_message.edit(
                        content='This draft expired. Run /gbopmessage again. Nothing was sent.', embed=None, view=None,
                    )
                except Exception:
                    logger.warning('GBOP owner-message expired draft could not be updated')


class OwnerBroadcastSetupView(discord.ui.View):
    def __init__(self, wizard):
        super().__init__(timeout=max(0.01, wizard.expires_at - time.monotonic()))
        self.wizard = wizard
        self.revision = wizard.revision
        stage = wizard.stage
        if stage != 'audience':
            self.remove_item(self.choose_audience)
        if stage != 'members':
            self.remove_item(self.choose_members)
        if stage != 'compose':
            self.remove_item(self.compose)
            self.remove_item(self.paste_media)
        if stage == 'audience':
            self.remove_item(self.back)
        if stage == 'compose' and wizard.text:
            self.compose.label = 'Edit message'
        if stage == 'members' and len(wizard.selected_ids) <= 25:
            self.choose_members.default_values = [discord.Object(id=uid) for uid in wizard.selected_ids]

    def setup_embed(self):
        wizard = self.wizard
        if wizard.stage == 'audience':
            return discord.Embed(title='GBOP Message · choose audience', description=(
                'Who should receive this message? Choose an audience below.\n'
                'Next: choose members if needed, write your message, then review and confirm. '
                'Nothing sends until you press Confirm send. Drafts expire 10 minutes after starting.'
            ))
        if wizard.stage == 'members':
            notice = ('Choose current human server members with or without GBOP access.'
                      if wizard.audience == 'selected' else
                      'Choose eligible GBOP members to exclude. The remaining audience stays GBOP-only.')
            return discord.Embed(title='GBOP Message · choose members', description=(
                f'**{AUDIENCE_LABELS[wizard.audience]}**\n{notice}\n'
                'Search and select up to 25 people. Then write your message. Nothing has been sent.'
            ))
        selection = (f'\n{len(wizard.selected_ids)} member(s) '
                     + ('excluded.' if wizard.audience == 'all_except' else 'selected.')
                     if wizard.selected_ids else '')
        action = 'Edit message' if wizard.text else 'Write message'
        return discord.Embed(title='GBOP Message · write your message', description=(
            f'**{AUDIENCE_LABELS[wizard.audience]}**{selection}\n'
            + ('Image attached. The message text is optional.\n' if wizard.image else '')
            + f'Press {action} to open the form. Submit it to see the exact message '
            'and every recipient before confirming. Or press Paste image / GIF to compose '
            'in a private DM using normal paste or the Discord GIF picker; no saved file needed. '
            'If you close the form, reopen it here. '
            'Use Back to change the audience or members. Nothing has been sent.'
        ))

    async def interaction_check(self, interaction: discord.Interaction):
        if not await self.wizard.check(interaction, self.revision):
            return False
        # discord.py refreshes a view timeout on interaction; retain this draft's absolute deadline.
        self.timeout = max(0.01, self.wizard.expires_at - time.monotonic())
        return True

    @discord.ui.select(placeholder='Who should receive this message?', min_values=1, max_values=1, row=0,
        options=[
            discord.SelectOption(label='All eligible GBOP members', value='all', description='Only members with current GBOP access'),
            discord.SelectOption(label='Selected server members', value='selected', description='Pick people with or without GBOP access'),
            discord.SelectOption(label='All GBOP members except…', value='all_except', description='Pick eligible members to exclude'),
            discord.SelectOption(label='All human server members', value='all_server_members', description='Everyone in the server, with or without GBOP access'),
        ])
    async def choose_audience(self, interaction: discord.Interaction, select: discord.ui.Select):
        async with self.wizard.lock:
            if not await self.interaction_check(interaction):
                return
            if len(select.values) != 1 or select.values[0] not in AUDIENCE_LABELS:
                await self.wizard.reply(interaction, 'Choose one of the four audiences.')
                return
            self.wizard.audience = select.values[0]
            self.wizard.selected_ids = ()
            await self.wizard.show(interaction, 'members' if self.wizard.audience in ('selected', 'all_except') else 'compose')

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder='Search server members (any role)',
                       min_values=1, max_values=25, row=1)
    async def choose_members(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        async with self.wizard.lock:
            if not await self.interaction_check(interaction):
                return
            ids = tuple(user.id for user in select.values)
            if (not 1 <= len(ids) <= 25
                    or any(type(uid) is not int or not 0 < uid < 2**64 for uid in ids)):
                await self.wizard.reply(interaction, 'Choose between 1 and 25 server users.')
                return
            self.wizard.selected_ids = tuple(dict.fromkeys(ids))
            await self.wizard.show(interaction, 'compose')

    @discord.ui.button(label='Write message', style=discord.ButtonStyle.primary, row=2)
    async def compose(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.wizard.lock:
            if not await self.interaction_check(interaction):
                return
            if self.wizard.stage == 'resolving':
                await self.wizard.reply(interaction, 'The preview is being checked. You can go Back or Cancel.')
                return
            self.wizard.modal_token += 1
            # Opening a modal must be the initial acknowledgement: no defer or membership lookup first.
            await interaction.response.send_modal(OwnerBroadcastComposeModal(self.wizard))

    @discord.ui.button(label='Paste image / GIF', style=discord.ButtonStyle.primary, row=2)
    async def paste_media(self, interaction: discord.Interaction, button: discord.ui.Button):
        wizard = self.wizard
        async with wizard.lock:
            if not await self.interaction_check(interaction):
                return
            if wizard.stage != 'compose':
                await wizard.reply(interaction, 'Use Back or wait for the current preview.')
                return
            await interaction.response.defer(ephemeral=True, thinking=False)
            capture = None
            try:
                channel = await interaction.user.create_dm()
                capture = OwnerBroadcastDMCapture(wizard, channel.id)
                capture.prompt = await channel.send(
                    'Paste your image here, pick a GIF with Discord’s GIF button, or type your message. '
                    'A caption is optional. Your next message becomes a private preview for '
                    f'**{AUDIENCE_LABELS[wizard.audience]}**'
                    + (f' ({len(wizard.selected_ids)} selected).' if wizard.selected_ids else '.')
                    + '\nNothing goes to members until you review the recipients and press Confirm send. '
                    'Use Cancel message or type cancel to return to normal chat. This draft lasts 10 minutes from when you started it.',
                    view=capture, allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                if capture is not None:
                    capture.finish('closed')
                await wizard.reply(interaction, 'I could not open your private composer. Allow DMs from this server, then try again.')
                return
            old_capture = OWNER_MESSAGE_CAPTURES.get(wizard.owner_id)
            if old_capture is not None:
                old_capture.finish('replaced')
            OWNER_MESSAGE_CAPTURES[wizard.owner_id] = capture
            if old_capture is not None:
                await old_capture.update_prompt('Replaced by your new message composer below. Nothing was sent.')
            await wizard.close(interaction,
                f'[Open your private composer](https://discord.com/channels/@me/{channel.id}). '
                'Paste your image or choose a GIF there, then review and confirm.')

    @discord.ui.button(label='Back', style=discord.ButtonStyle.secondary, row=2)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.wizard.lock:
            if not await self.interaction_check(interaction):
                return
            stage = ('members' if self.wizard.stage in ('compose', 'resolving')
                     and self.wizard.audience in ('selected', 'all_except') else 'audience')
            await self.wizard.show(interaction, stage)

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary, row=2)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with self.wizard.lock:
            if await self.interaction_check(interaction):
                await self.wizard.close(interaction, 'GBOP message cancelled. Nothing was sent.')

    async def on_timeout(self):
        await self.wizard.expire(self.revision)


class OwnerBroadcastComposeModal(discord.ui.Modal):
    def __init__(self, wizard):
        super().__init__(title='Write GBOP Message', timeout=max(0.01, wizard.expires_at - time.monotonic()))
        self.wizard = wizard
        self.revision = wizard.revision
        self.modal_token = wizard.modal_token
        self.message_text = discord.ui.TextInput(
            label='Message (optional)' if wizard.image else 'Message',
            style=discord.TextStyle.paragraph, required=wizard.image is None,
            min_length=0 if wizard.image else 1, max_length=1800, default=wizard.text,
            placeholder='Write the message recipients will receive…',
        )
        self.add_item(self.message_text)

    async def on_submit(self, interaction: discord.Interaction):
        wizard = self.wizard
        async with wizard.lock:
            if not await wizard.check(interaction, self.revision, self.modal_token):
                return
            text = str(self.message_text)
            try:
                owner_message(text, wizard.image)
            except ValueError as exc:
                await wizard.reply(interaction, str(exc))
                return
            # Consume this submission before resolving anything. Back/Cancel remain available while resolving.
            wizard.modal_token += 1
            wizard.text = text
            wizard.stage = 'resolving'
            token = wizard.modal_token
            audience, ids = wizard.audience, wizard.selected_ids
            try:
                await interaction.response.defer(ephemeral=True, thinking=False)
            except Exception:
                wizard.stage = 'compose'
                raise
        try:
            draft = await _resolve_owner_broadcast_draft(text, audience, ids, wizard.image)
        except Exception as exc:
            async with wizard.lock:
                if not await wizard.check(interaction, self.revision, token):
                    return
                wizard.stage = 'compose'
                message = str(exc) if isinstance(exc, ValueError) else 'The preview could not be checked. Please try again. Nothing was sent.'
                await wizard.reply(interaction, message)
            return
        async with wizard.lock:
            if not await wizard.check(interaction, self.revision, token):
                return
            wizard.current_view.stop()
            wizard.revision += 1
            wizard.stage = 'preview'
            view = OwnerBroadcastGuidedPreview(draft, wizard)
            wizard.current_view = view
            try:
                wizard.preview_message = view.preview_message = await interaction.edit_original_response(
                    content=draft.message, embed=view.preview_embed(), view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                wizard.closed = True
                view.state = 'closed'
                view.stop()
                raise


class OwnerBroadcastGuidedPreview(OwnerBroadcastView):
    def __init__(self, draft, wizard):
        super().__init__(draft)
        self.wizard = wizard
        self.revision = wizard.revision
        self.lock = wizard.lock
        self.expires_at = wizard.expires_at
        self.timeout = max(0.01, self.expires_at - time.monotonic())
        if wizard.audience not in ('selected', 'all_except'):
            self.remove_item(self.edit_members)

    def preview_embed(self):
        embed = super().preview_embed()
        embed.set_footer(text=embed.footer.text.replace(
            'Expires in 10 minutes.', 'Draft expires 10 minutes after starting.',
        ))
        return embed

    async def interaction_check(self, interaction: discord.Interaction):
        if not await super().interaction_check(interaction):
            return False
        # A delayed duplicate must never turn an in-flight/completed send into a false expiry notice.
        if self.state != 'pending':
            await self.wizard.reply(interaction, 'This preview is already closed or sending. It cannot be sent again.')
            return False
        if not await self.wizard.check(interaction, self.revision):
            return False
        self.timeout = max(0.01, self.expires_at - time.monotonic())
        return True

    async def _edit_step(self, interaction, stage):
        async with self.lock:
            if not await self._pending(interaction):
                return
            self.state = 'replaced'
            await self.wizard.show(interaction, stage)

    @discord.ui.button(label='Edit message', style=discord.ButtonStyle.secondary, row=1)
    async def edit_message(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._edit_step(interaction, 'compose')

    @discord.ui.button(label='Edit audience', style=discord.ButtonStyle.secondary, row=1)
    async def edit_audience(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._edit_step(interaction, 'audience')

    @discord.ui.button(label='Edit members', style=discord.ButtonStyle.secondary, row=1)
    async def edit_members(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._edit_step(interaction, 'members')

    async def on_timeout(self):
        if self.state == 'pending':
            await self.wizard.expire(self.revision)


@tree.command(
    name="gbopmessage",
    description="Owner-only guided message: choose audience, compose, preview, then confirm.",
    guild=GUILD,
)
@app_commands.describe(
    text="Optional shortcut: exact message up to 1,800 characters. Omit to use the guided message form.",
    audience="Use selected to pick server users; all/all_except use GBOP eligibility; all_server_members uses all.",
    members="Optional exact @user mentions/IDs. Leave blank for the selected/all_except server-user picker.",
    image="Optional PNG, JPEG, GIF, or WebP up to 10 MiB. Text is optional when an image is attached.",
    readiness="Preview the one-time fixed journaling-readiness announcement for eligible GBOP members.",
)
async def gbopmessage(
    interaction: discord.Interaction,
    text: str | None = None,
    audience: Literal['all', 'selected', 'all_server_members', 'all_except'] = 'all',
    members: str = '',
    image: discord.Attachment | None = None,
    readiness: bool = False,
):
    if not is_owner(interaction.user) or interaction.guild_id != GTOP_GUILD_ID:
        await interaction.response.send_message(
            "⛔ Only the GBOP owner can preview a GBOP message in the G.T.O.P server.", ephemeral=True,
        )
        return
    if readiness:
        if text is not None or image is not None or audience not in ('all', 'all_except'):
            await interaction.response.send_message(
                'The readiness announcement uses its fixed message, no image, and eligible GBOP members only.',
                ephemeral=True)
            return
        try:
            # Exclusions must be explicit; do not pass the fixed campaign through
            # an unrestricted composer or a server-wide member picker.
            parse_selection(audience, members)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        text = readiness_announcement.TEXT
    uploaded_image = None
    if image is not None:
        await interaction.response.defer(ephemeral=True)
        try:
            uploaded_image = await read_broadcast_image(image)
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
    reply = interaction.followup.send if image is not None else interaction.response.send_message
    if text is None:
        try:
            ids = parse_selection(audience, members) if members.strip() or audience not in ('selected', 'all_except') else ()
        except ValueError as exc:
            await reply(str(exc), ephemeral=True)
            return
        stage = ('audience' if audience == 'all' else
                 'members' if audience in ('selected', 'all_except') and not ids else 'compose')
        wizard = OwnerBroadcastWizard(audience, ids, stage, uploaded_image)
        view = wizard.replace(stage)
        if uploaded_image:
            wizard.preview_message = await reply(
                embed=view.setup_embed(), view=view, ephemeral=True, wait=True,
                allowed_mentions=discord.AllowedMentions.none(), file=uploaded_image.to_file(),
            )
        else:
            await reply(embed=view.setup_embed(), view=view, ephemeral=True,
                        allowed_mentions=discord.AllowedMentions.none())
            wizard.preview_message = await interaction.original_response()
        return
    try:
        owner_message(text, uploaded_image)
        use_picker = audience in ('selected', 'all_except') and not members.strip()
        selected_ids = () if use_picker else parse_selection(audience, members)
    except ValueError as exc:
        await reply(str(exc), ephemeral=True)
        return
    if image is None:
        await interaction.response.defer(ephemeral=True)
    if use_picker:
        view = OwnerBroadcastMemberPicker(text, audience, uploaded_image)
        view.preview_message = await interaction.followup.send(
            owner_message(text, uploaded_image), embed=view.picker_embed(), view=view, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(), wait=True,
            **({'file': uploaded_image.to_file()} if uploaded_image else {}),
        )
        return
    try:
        draft = await _resolve_owner_broadcast_draft(text, audience, selected_ids, uploaded_image)
        if readiness:
            draft = readiness_announcement.bind_draft(draft)
    except ValueError as exc:
        await interaction.followup.send(str(exc), ephemeral=True)
        return
    view = OwnerBroadcastView(draft)
    view.preview_message = await interaction.followup.send(
        draft.message, embed=view.preview_embed(), view=view, ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(), wait=True,
        **({'file': uploaded_image.to_file()} if uploaded_image else {}),
    )


# -----------------------------
# THESIS ENGINE V1
# -----------------------------

def init_thesis_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS theses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                asset TEXT NOT NULL,
                direction TEXT NOT NULL,
                play TEXT NOT NULL,
                session TEXT,
                crt_variant TEXT,
                htf_context TEXT,
                liquidity_purged TEXT,
                objective TEXT NOT NULL,
                thesis_invalidation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                max_r REAL NOT NULL DEFAULT 1.0,
                final_result_r REAL,
                close_note TEXT,
                created_at TEXT NOT NULL,
                closed_at TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS thesis_executions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thesis_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                entry_model TEXT NOT NULL,
                tier INTEGER NOT NULL,
                risk_r REAL NOT NULL,
                entry_invalidation TEXT,
                note TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(thesis_id) REFERENCES theses(id)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS thesis_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thesis_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                details TEXT,
                result_r REAL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(thesis_id) REFERENCES theses(id)
            )
        """)


def get_thesis(thesis_id: int, user_id: int):
    with db() as conn:
        return conn.execute("""
            SELECT *
            FROM theses
            WHERE id=? AND guild_id=? AND user_id=?
        """, (
            thesis_id,
            GTOP_GUILD_ID,
            user_id
        )).fetchone()

def trade_number_for_id(user_id: int, thesis_id: int):
    return trade_number(db, GTOP_GUILD_ID, user_id, thesis_id)


def trade_id_from_number(user_id: int, number: int):
    return trade_record_id(db, GTOP_GUILD_ID, user_id, number)


def next_trade_number(user_id: int):
    with db() as conn:
        count = conn.execute("""
            SELECT COUNT(*)
            FROM theses
            WHERE guild_id=? AND user_id=?
        """, (
            GTOP_GUILD_ID,
            user_id
        )).fetchone()[0]

    return int(count) + 1
def thesis_used_r(thesis_id: int):
    with db() as conn:
        value = conn.execute("""
            SELECT COALESCE(SUM(risk_r), 0)
            FROM thesis_executions
            WHERE thesis_id=? AND guild_id=?
        """, (
            thesis_id,
            GTOP_GUILD_ID
        )).fetchone()[0]

    return float(value or 0)


def thesis_remaining_r(thesis_id: int):
    return max(0.0, 1.0 - thesis_used_r(thesis_id))


thesis = app_commands.Group(
    name="thesis",
    description="GTOP thesis and risk-budget controls."
)


@thesis.command(
    name="open",
    description="Open a new GTOP directional thesis."
)
@app_commands.describe(
    asset="Example: NAS100, Gold, Silver, Oil",
    direction="Bullish or Bearish",
    play="GTOP play controlling the opportunity",
    session="Example: Day Shift or Night Shift",
    objective="Predetermined drawn liquidity/objective",
    thesis_invalidation="What structurally invalidates the entire thesis",
    crt_variant="Optional CRT variant, example V2 or V6",
    htf_context="Optional higher-timeframe narrative",
    liquidity_purged="Optional liquidity already purged"
)
@app_commands.choices(
    direction=[
        app_commands.Choice(name="Bullish", value="Bullish"),
        app_commands.Choice(name="Bearish", value="Bearish"),
    ],
    play=[
        app_commands.Choice(name="Young Lefty (7-8-9)", value="Young Lefty"),
        app_commands.Choice(name="9ate8", value="9ate8"),
        app_commands.Choice(name="Monday Range", value="Monday Range"),
        app_commands.Choice(name="Golden Candle Time (GCT)", value="GCT"),
        app_commands.Choice(name="CBDR", value="CBDR"),
    ]
)
async def thesis_open(
    interaction: discord.Interaction,
    asset: str,
    direction: app_commands.Choice[str],
    play: app_commands.Choice[str],
    session: str,
    objective: str,
    thesis_invalidation: str,
    crt_variant: str = "",
    htf_context: str = "",
    liquidity_purged: str = ""
):
    if not await require_member(interaction):
        return

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        cur = conn.execute("""
            INSERT INTO theses (
                guild_id,
                user_id,
                asset,
                direction,
                play,
                session,
                crt_variant,
                htf_context,
                liquidity_purged,
                objective,
                thesis_invalidation,
                status,
                max_r,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1.0, ?)
        """, (
            GTOP_GUILD_ID,
            interaction.user.id,
            asset.strip(),
            direction.value,
            play.value,
            session.strip(),
            crt_variant.strip(),
            htf_context.strip(),
            liquidity_purged.strip(),
            objective.strip(),
            thesis_invalidation.strip(),
            now()
        ))

        thesis_id = cur.lastrowid
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, thesis_id,
            fields={'description': f'{asset.strip()} {direction.value} · {play.value}'}, timestamp=now())

    await interaction.response.send_message(
        f"🧠 **Trade #{trade_number_for_id(interaction.user.id, thesis_id)} opened.**\n"
        f"Asset: **{asset}**\n"
        f"Direction: **{direction.value}**\n"
        f"Play: **{play.value}**\n"
        f"Objective: **{objective}**\n"
        f"Risk Budget: **1.00R**\n"
        f"Remaining: **1.00R**",
        ephemeral=True
    )


@thesis.command(
    name="status",
    description="View the current state of a GTOP thesis."
)
async def thesis_status(
    interaction: discord.Interaction,
    thesis_id: int
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    row = get_thesis(thesis_id, interaction.user.id)

    if row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    from gbop_voice_web.trade_numbers import recorded_trade_risk
    used = recorded_trade_risk(db, GTOP_GUILD_ID, interaction.user.id, thesis_id)
    remaining = thesis_remaining_r(thesis_id)

    await interaction.response.send_message(
        f"**Trade #{visible_number}**\n"
        f"Asset: **{row['asset']}**\n"
        f"Direction: **{row['direction']}**\n"
        f"Play: **{row['play']}**\n"
        f"Session: **{row['session'] or 'Not specified'}**\n"
        f"CRT Variant: **{row['crt_variant'] or 'Not specified'}**\n"
        f"Objective: **{row['objective']}**\n"
        f"Status: **{row['status']}**\n\n"
        f"Risk Used: **{format_r(used)}**\n"
        f"Risk Remaining: **{format_r(remaining) if row['status'] == 'OPEN' else 'Not an open risk position'}**\n\n"
        f"Thesis Invalidation: {row['thesis_invalidation']}",
        ephemeral=True
    )


# -----------------------------
# EXECUTION ENGINE V2
# -----------------------------

def init_risk_flags_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS risk_flags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thesis_id INTEGER NOT NULL,
                execution_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                rule_code TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)


def record_risk_flag(
    thesis_id: int,
    execution_id: int,
    user_id: int,
    rule_code: str,
    message: str
):
    with db() as conn:
        conn.execute("""
            INSERT INTO risk_flags (
                thesis_id,
                execution_id,
                guild_id,
                user_id,
                rule_code,
                message,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            thesis_id,
            execution_id,
            GTOP_GUILD_ID,
            user_id,
            rule_code,
            message,
            now()
        ))


execution = app_commands.Group(
    name="execution",
    description="Record and review executions inside a GTOP thesis."
)


@execution.command(
    name="log",
    description="Record an actual execution inside a GTOP thesis."
)
@app_commands.describe(
    thesis_id="Your displayed Trade # for this execution",
    entry_model="Recognized GTOP execution model",
    tier="GTOP Risk Protocol tier",
    risk_r="Actual risk used on the execution",
    entry_invalidation="What invalidates this specific execution",
    note="Optional execution note"
)
@app_commands.choices(
    entry_model=[
        app_commands.Choice(name="Model 1 / CSD", value="Model 1"),
        app_commands.Choice(name="Turtle Wick Soup", value="Turtle Wick Soup"),
        app_commands.Choice(name="Turtle Body Soup", value="Turtle Body Soup"),
        app_commands.Choice(name="Super Soup", value="Super Soup"),
        app_commands.Choice(name="KOD Turtle Soup", value="KOD Turtle Soup"),
        app_commands.Choice(name="Breaker / OTE", value="Breaker / OTE"),
        app_commands.Choice(name="Blessed Thief", value="Blessed Thief"),
        app_commands.Choice(name="SMT Refinement", value="SMT"),
        app_commands.Choice(name="88.7 / OTE Refinement", value="88.7 OTE"),
    ],
    tier=[
        app_commands.Choice(name="Tier 1 — Super Soup of Body", value=1),
        app_commands.Choice(name="Tier 2 — Model 1 / Wick / KOD", value=2),
        app_commands.Choice(name="Tier 3 — Breaker / OTE / Blessed Thief", value=3),
    ]
)
async def execution_log(
    interaction: discord.Interaction,
    thesis_id: int,
    entry_model: app_commands.Choice[str],
    tier: app_commands.Choice[int],
    risk_r: float,
    entry_invalidation: str = "",
    note: str = ""
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    thesis_row = get_thesis(thesis_id, interaction.user.id)

    if thesis_row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    if thesis_row["status"] != "OPEN":
        await interaction.response.send_message(
            f"❌ Trade #{visible_number} is **{thesis_row['status']}** and cannot accept new executions.",
            ephemeral=True
        )
        return

    if not math.isfinite(risk_r) or risk_r <= 0:
        await interaction.response.send_message(
            "❌ Risk must be greater than 0R.",
            ephemeral=True
        )
        return

    used_before = thesis_used_r(thesis_id)
    projected_total = risk_r + used_before
    profile = get_profile(db, GTOP_GUILD_ID, interaction.user.id)
    effective_tier = ai_infer_tier(entry_model.value, tier.value)
    tier_limit = member_tier_limit(profile, effective_tier)

    warnings = []
    mismatch = classification_warning(entry_model.value, tier.value)
    if mismatch:
        warnings.append(("TIER_CLASSIFICATION", mismatch))
    tier_total = tier_used_r(db, thesis_id, effective_tier) + risk_r
    if tier_total > tier_limit + 0.0001:
        warnings.append(("TIER_BUDGET", f"Cumulative tier risk {tier_total:.2f}R exceeds its {tier_limit:.2f}R allocation."))

    if risk_r > tier_limit + 0.0001:
        warnings.append((
            "TIER_ALLOCATION",
            f"Tier {tier.value} maximum is {tier_limit:.2f}R, "
            f"but {risk_r:.2f}R was used."
        ))

    if projected_total > 1.0 + 0.0001:
        warnings.append((
            "THESIS_BUDGET",
            f"Thesis risk budget is 1.00R. "
            f"This execution brings total recorded risk to {projected_total:.2f}R."
        ))

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (thesis_id, GTOP_GUILD_ID, interaction.user.id)).fetchone()
        if not current or current['status'] != 'OPEN':
            await interaction.response.send_message('This trade has closed or changed. Refresh its journal before adding details.', ephemeral=True)
            return
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, thesis_id)
        cur = conn.execute("""
            INSERT INTO thesis_executions (
                thesis_id,
                guild_id,
                user_id,
                entry_model,
                tier,
                risk_r,
                entry_invalidation,
                note,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            thesis_id,
            GTOP_GUILD_ID,
            interaction.user.id,
            entry_model.value,
            tier.value,
            risk_r,
            entry_invalidation.strip(),
            note.strip(),
            now()
        ))

        execution_id = cur.lastrowid

    for rule_code, message in warnings:
        record_risk_flag(
            thesis_id,
            execution_id,
            interaction.user.id,
            rule_code,
            message
        )

    used_after = thesis_used_r(thesis_id)
    remaining = thesis_remaining_r(thesis_id)
    over_budget = max(0.0, used_after - 1.0)

    if warnings:
        warning_text = "\n".join(
            f"⚠️ {message}" for _, message in warnings
        )

        response = (
            f"📝 **Execution #{execution_id} recorded.**\n"
            f"Trade: **#{visible_number}**\n"
            f"Entry Model: **{entry_model.value}**\n"
            f"Tier: **{tier.value}**\n"
            f"Actual Risk: **{risk_r:.2f}R**\n\n"
            f"**GTOP Risk Warning**\n"
            f"{warning_text}\n\n"
            f"Execution was **saved and flagged for review**.\n"
            f"Total Thesis Risk Recorded: **{used_after:.2f}R**\n"
            f"Remaining Protocol Budget: **{remaining:.2f}R**"
        )

        if over_budget > 0:
            response += (
                f"\nAmount Over 1R Budget: **{over_budget:.2f}R**"
            )

    else:
        response = (
            f"✅ **Execution #{execution_id} recorded within protocol.**\n"
            f"Trade: **#{visible_number}**\n"
            f"Entry Model: **{entry_model.value}**\n"
            f"Tier: **{tier.value}**\n"
            f"Actual Risk: **{risk_r:.2f}R**\n\n"
            f"Total Thesis Risk Recorded: **{used_after:.2f}R**\n"
            f"Remaining Thesis Ammunition: **{remaining:.2f}R**"
        )

    await interaction.response.send_message(
        response,
        ephemeral=True
    )


@execution.command(
    name="list",
    description="View executions recorded under a GTOP thesis."
)
@app_commands.describe(
    thesis_id="Your displayed Trade # to review",
    limit="Number of recent executions to show, 1-10"
)
async def execution_list(
    interaction: discord.Interaction,
    thesis_id: int,
    limit: int = 10
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    thesis_row = get_thesis(thesis_id, interaction.user.id)

    if thesis_row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    limit = max(1, min(limit, 10))

    with db() as conn:
        rows = conn.execute("""
            SELECT *
            FROM thesis_executions
            WHERE thesis_id=? AND guild_id=? AND user_id=?
            ORDER BY id DESC
            LIMIT ?
        """, (
            thesis_id,
            GTOP_GUILD_ID,
            interaction.user.id,
            limit
        )).fetchall()

    if not rows:
        await interaction.response.send_message(
            f"No executions recorded for Trade #{visible_number}.",
            ephemeral=True
        )
        return

    parts = [
        f"**Executions — Trade #{visible_number}**"
    ]

    with db() as conn:
        for row in rows:
            flags = conn.execute("""
                SELECT message
                FROM risk_flags
                WHERE execution_id=?
                ORDER BY id ASC
            """, (row["id"],)).fetchall()

            flag_text = (
                " ⚠️ FLAGGED"
                if flags
                else " ✅"
            )

            parts.append(
                f"\n**Execution #{row['id']}**{flag_text}"
                f"\nModel: {row['entry_model']}"
                f"\nTier: {row['tier']}"
                f"\nRisk: {row['risk_r']:.2f}R"
                f"\nInvalidation: {row['entry_invalidation'] or 'Not specified'}"
            )

            for flag in flags:
                parts.append(
                    f"\n⚠️ {flag['message']}"
                )

    used = thesis_used_r(thesis_id)
    remaining = thesis_remaining_r(thesis_id)

    parts.append(
        f"\n\n**Recorded Thesis Risk:** {used:.2f}R"
        f"\n**Remaining Protocol Budget:** {remaining:.2f}R"
    )

    await interaction.response.send_message(
        "\n".join(parts)[:1900],
        ephemeral=True
    )


@thesis.command(
    name="event",
    description="Record a development without resetting thesis risk."
)
@app_commands.describe(
    event="Example: Entry stopped, Partial taken, Profit protection",
    details="What happened",
    result_r="Optional realized result from this event"
)
async def thesis_event(
    interaction: discord.Interaction,
    thesis_id: int,
    event: str,
    details: str = "",
    result_r: float | None = None
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    row = get_thesis(thesis_id, interaction.user.id)

    if row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    if event.strip().casefold().startswith('journal_'):
        await interaction.response.send_message('That event name is reserved for the journal system.', ephemeral=True)
        return
    if result_r is not None and not math.isfinite(result_r):
        await interaction.response.send_message('Result R must be finite or unknown.', ephemeral=True)
        return
    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (thesis_id, GTOP_GUILD_ID, interaction.user.id)).fetchone()
        if not current or current['status'] != 'OPEN':
            await interaction.response.send_message('This trade has closed or changed. Refresh its journal before adding details.', ephemeral=True)
            return
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, thesis_id)
        conn.execute("""
            INSERT INTO thesis_events (
                thesis_id,
                guild_id,
                user_id,
                event,
                details,
                result_r,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            thesis_id,
            GTOP_GUILD_ID,
            interaction.user.id,
            event.strip(),
            details.strip(),
            result_r,
            now()
        ))

    remaining = thesis_remaining_r(thesis_id)

    await interaction.response.send_message(
        f"📝 **Thesis event recorded.**\n"
        f"Trade: **#{visible_number}**\n"
        f"Event: **{event}**\n"
        f"Remaining thesis ammunition: **{remaining:.2f}R**\n\n"
        f"Risk budget was **not reset**.",
        ephemeral=True
    )


@thesis.command(
    name="close",
    description="Close a completed GTOP thesis."
)
async def thesis_close(
    interaction: discord.Interaction,
    thesis_id: int,
    final_result_r: float | None = None,
    note: str = ""
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    row = get_thesis(thesis_id, interaction.user.id)

    if row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (thesis_id, GTOP_GUILD_ID, interaction.user.id)).fetchone()
        if not current or current['status'] != 'OPEN':
            await interaction.response.send_message('This trade has already closed or changed. Read its journal before retrying.', ephemeral=True)
            return
        conn.execute("""
            UPDATE theses
            SET status='CLOSED',
                final_result_r=?,
                close_note=?,
                closed_at=?
            WHERE id=? AND guild_id=? AND user_id=?
        """, (
            final_result_r,
            note.strip(),
            now(),
            thesis_id,
            GTOP_GUILD_ID,
            interaction.user.id
        ))

        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, thesis_id,
            fields={'description': note.strip() or row['close_note'] or f"{row['asset']} {row['direction']} · {row['play']}", 'result_r': final_result_r}, timestamp=now())

    await interaction.response.send_message(
        f"✅ **Trade #{visible_number} closed.**\n"
        f"Final Result: **{format_r(final_result_r)}**",
        ephemeral=True
    )


@thesis.command(
    name="invalidate",
    description="Mark the entire directional thesis as structurally invalid."
)
async def thesis_invalidate(
    interaction: discord.Interaction,
    thesis_id: int,
    reason: str
):
    if not await require_member(interaction):
        return

    visible_number = thesis_id
    thesis_id = trade_id_from_number(interaction.user.id, visible_number)
    if thesis_id is None:
        await interaction.response.send_message('Trade number not found in your account.', ephemeral=True)
        return

    row = get_thesis(thesis_id, interaction.user.id)

    if row is None:
        await interaction.response.send_message(
            "❌ Thesis not found.",
            ephemeral=True
        )
        return

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (thesis_id, GTOP_GUILD_ID, interaction.user.id)).fetchone()
        if not current or current['status'] != 'OPEN':
            await interaction.response.send_message('This trade has already closed or changed. Read its journal before retrying.', ephemeral=True)
            return
        conn.execute("""
            UPDATE theses
            SET status='INVALIDATED',
                close_note=?,
                closed_at=?
            WHERE id=? AND guild_id=? AND user_id=?
        """, (
            reason.strip(),
            now(),
            thesis_id,
            GTOP_GUILD_ID,
            interaction.user.id
        ))

        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, thesis_id,
            fields={'description': reason.strip()}, timestamp=now())

    await interaction.response.send_message(
        f"⛔ **Trade #{visible_number} invalidated.**\n"
        f"Reason: {reason}",
        ephemeral=True
    )


tree.add_command(thesis, guild=GUILD)
tree.add_command(execution, guild=GUILD)



# -----------------------------
# MEMBER TRADE FLOW V2
# -----------------------------

def init_member_trade_flow_db():
    with db() as conn:
        # Link journal records directly to their trade/thesis.
        journal_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(journals)"
            ).fetchall()
        }

        if "thesis_id" not in journal_cols:
            conn.execute(
                "ALTER TABLE journals ADD COLUMN thesis_id INTEGER"
            )

        # Store protocol violations without preventing journaling.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS risk_flags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thesis_id INTEGER NOT NULL,
                execution_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                rule_code TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)


def member_risk_flag(
    thesis_id,
    execution_id,
    user_id,
    rule_code,
    message
):
    with db() as conn:
        conn.execute("""
            INSERT INTO risk_flags (
                thesis_id,
                execution_id,
                guild_id,
                user_id,
                rule_code,
                message,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            thesis_id,
            execution_id,
            GTOP_GUILD_ID,
            user_id,
            rule_code,
            message,
            now()
        ))


def open_member_trades(user_id):
    with db() as conn:
        return conn.execute("""
            SELECT *
            FROM theses
            WHERE guild_id=?
              AND user_id=?
              AND status='OPEN'
            ORDER BY id DESC
        """, (
            GTOP_GUILD_ID,
            user_id
        )).fetchall()


async def save_member_trade(
    interaction,
    asset,
    direction,
    play,
    entry_model,
    tier,
    risk_r
):
    # A modal can remain open after activation, consent or access changes.
    if not await require_member(interaction):
        return
    # Create thesis behind the scenes.
    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
        cur = conn.execute("""
            INSERT INTO theses (
                guild_id,
                user_id,
                asset,
                direction,
                play,
                session,
                crt_variant,
                htf_context,
                liquidity_purged,
                objective,
                thesis_invalidation,
                status,
                max_r,
                created_at
            )
            VALUES (
                ?, ?, ?, ?, ?, '',
                '', '', '',
                'Not specified at entry',
                'Not specified at entry',
                'OPEN', 1.0, ?
            )
        """, (
            GTOP_GUILD_ID,
            interaction.user.id,
            asset.strip(),
            direction,
            play,
            now()
        ))

        trade_id = cur.lastrowid

        # Create Execution #1 automatically.
        cur = conn.execute("""
            INSERT INTO thesis_executions (
                thesis_id,
                guild_id,
                user_id,
                entry_model,
                tier,
                risk_r,
                entry_invalidation,
                note,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, '', '', ?)
        """, (
            trade_id,
            GTOP_GUILD_ID,
            interaction.user.id,
            entry_model.strip(),
            tier,
            risk_r,
            now()
        ))

        execution_id = cur.lastrowid
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, trade_id,
            fields={'description': f'{asset.strip()} {direction} · {play}'}, timestamp=now())
    trade_number = trade_number_for_id(interaction.user.id, trade_id)
    warnings = []
    mismatch = classification_warning(entry_model, tier)
    if mismatch:
        warnings.append(("TIER_CLASSIFICATION", mismatch))

    profile = get_profile(db, GTOP_GUILD_ID, interaction.user.id)
    effective_tier = ai_infer_tier(entry_model, tier)
    tier_limit = member_tier_limit(profile, effective_tier)

    if risk_r > tier_limit + 0.0001:
        warnings.append((
            "TIER_ALLOCATION",
            f"Tier {tier} guideline maximum is "
            f"{tier_limit:.2f}R, but {risk_r:.2f}R was used."
        ))

    if risk_r > 1.0 + 0.0001:
        warnings.append((
            "THESIS_BUDGET",
            f"The GTOP thesis budget is 1.00R, "
            f"but {risk_r:.2f}R was used."
        ))

    for code_name, message in warnings:
        member_risk_flag(
            trade_id,
            execution_id,
            interaction.user.id,
            code_name,
            message
        )

    warning_text = ""

    if warnings:
        warning_text = (
            "\n\n**⚠️ GTOP Risk Review**\n"
            + "\n".join(
                f"• {message}"
                for _, message in warnings
            )
            + "\n\nThe execution was **saved and flagged**, not blocked."
        )

    await interaction.response.send_message(
        f"🏆 **Trade #{trade_number} opened.**\n"
        f"Asset: **{asset}**\n"
        f"Direction: **{direction}**\n"
        f"Play: **{play}**\n"
        f"Entry Model: **{entry_model}**\n"
        f"Tier: **{tier}**\n"
        f"Actual Risk: **{risk_r:.2f}R**"
        f"{warning_text}\n\n"
        f"Trade normally. When you're finished, use **`/close`**.",
        ephemeral=True
    )


class TradeOtherDetailsModal(
    discord.ui.Modal,
    title="GTOP Trade Details"
):
    def __init__(
        self,
        asset,
        direction,
        play,
        entry_model,
        tier,
        risk_r
    ):
        super().__init__()

        self.asset_value = asset
        self.direction_value = direction
        self.play_value = play
        self.entry_model_value = entry_model
        self.tier_value = tier
        self.risk_value = risk_r

        self.custom_play_input = None
        self.custom_entry_input = None

        if play == "OTHER":
            self.custom_play_input = discord.ui.TextInput(
                label="Play / Setup Used",
                placeholder="Example: H4 setup, Daily Range, custom model...",
                required=True,
                max_length=150
            )
            self.add_item(self.custom_play_input)

        if entry_model == "OTHER":
            self.custom_entry_input = discord.ui.TextInput(
                label="Entry Model Used",
                placeholder="Enter the actual entry model used...",
                required=True,
                max_length=150
            )
            self.add_item(self.custom_entry_input)

    async def on_submit(
        self,
        interaction: discord.Interaction
    ):
        play_name = self.play_value
        model_name = self.entry_model_value

        if self.custom_play_input is not None:
            play_name = str(
                self.custom_play_input
            ).strip()

        if self.custom_entry_input is not None:
            model_name = str(
                self.custom_entry_input
            ).strip()

        await save_member_trade(
            interaction,
            self.asset_value,
            self.direction_value,
            play_name,
            model_name,
            self.tier_value,
            self.risk_value
        )


@tree.command(
    name="trade",
    description="Start and log a GTOP trade.",
    guild=GUILD
)
@app_commands.describe(
    asset="Asset being traded",
    direction="Directional thesis",
    play="GTOP play",
    entry_model="Entry model actually used",
    tier="GTOP Risk Protocol tier",
    risk_r="Actual risk used in R"
)
@app_commands.choices(
    direction=[
        app_commands.Choice(
            name="Bullish",
            value="Bullish"
        ),
        app_commands.Choice(
            name="Bearish",
            value="Bearish"
        ),
    ],
    play=[
        app_commands.Choice(name="Young Lefty (7-8-9)", value="Young Lefty"),
        app_commands.Choice(
            name="9ate8",
            value="9ate8"
        ),
        app_commands.Choice(
            name="Monday Range",
            value="Monday Range"
        ),
        app_commands.Choice(
            name="Golden Candle Time (GCT)",
            value="GCT"
        ),
        app_commands.Choice(
            name="CBDR",
            value="CBDR"
        ),
        app_commands.Choice(
            name="Other",
            value="OTHER"
        ),
    ],
    entry_model=[
        app_commands.Choice(
            name="Model 1 / CSD",
            value="Model 1"
        ),
        app_commands.Choice(
            name="Turtle Wick Soup",
            value="Turtle Wick Soup"
        ),
        app_commands.Choice(
            name="Turtle Body Soup",
            value="Turtle Body Soup"
        ),
        app_commands.Choice(
            name="Super Soup",
            value="Super Soup"
        ),
        app_commands.Choice(name="KOD Turtle Soup", value="KOD Turtle Soup"),
        app_commands.Choice(name="Breaker / OTE", value="Breaker / OTE"),
        app_commands.Choice(
            name="Blessed Thief",
            value="Blessed Thief"
        ),
        app_commands.Choice(
            name="SMT Refinement",
            value="SMT"
        ),
        app_commands.Choice(
            name="88.7 / OTE Refinement",
            value="88.7 OTE"
        ),
        app_commands.Choice(
            name="Other",
            value="OTHER"
        ),
    ],
    tier=[
        app_commands.Choice(
            name="Tier 1 — Super Soup of Body",
            value=1
        ),
        app_commands.Choice(
            name="Tier 2 — Model 1 / Wick / KOD",
            value=2
        ),
        app_commands.Choice(
            name="Tier 3 — Breaker / OTE / Blessed Thief",
            value=3
        ),
    ]
)
async def trade(
    interaction: discord.Interaction,
    asset: str,
    direction: app_commands.Choice[str],
    play: app_commands.Choice[str],
    entry_model: app_commands.Choice[str],
    tier: app_commands.Choice[int],
    risk_r: float
):
    if not await require_member(interaction):
        return

    if risk_r <= 0:
        await interaction.response.send_message(
            "❌ Risk must be greater than 0R.",
            ephemeral=True
        )
        return

    if (
        play.value == "OTHER"
        or entry_model.value == "OTHER"
    ):
        await interaction.response.send_modal(
            TradeOtherDetailsModal(
                asset,
                direction.value,
                play.value,
                entry_model.value,
                tier.value,
                risk_r
            )
        )
        return

    await save_member_trade(
        interaction,
        asset,
        direction.value,
        play.value,
        entry_model.value,
        tier.value,
        risk_r
    )


# -----------------------------
# ADDITIONAL ENTRY FLOW
# -----------------------------

async def save_additional_entry(
    interaction,
    trade_id,
    entry_model,
    tier,
    risk_r
):
    # Recheck at submission, including forms opened before a pause/revocation.
    if not await require_member(interaction):
        return
    trade_row = get_thesis(
        trade_id,
        interaction.user.id
    )

    if trade_row is None or trade_row["status"] != "OPEN":
        await interaction.response.send_message(
            "❌ That open trade could not be found.",
            ephemeral=True
        )
        return

    used_before = thesis_used_r(trade_id)
    projected_total = risk_r + used_before
    profile = get_profile(db, GTOP_GUILD_ID, interaction.user.id)
    effective_tier = ai_infer_tier(entry_model, tier)
    tier_limit = member_tier_limit(profile, effective_tier)

    warnings = []
    mismatch = classification_warning(entry_model, tier)
    if mismatch:
        warnings.append(("TIER_CLASSIFICATION", mismatch))
    tier_total = tier_used_r(db, trade_id, effective_tier) + risk_r
    if tier_total > tier_limit + 0.0001:
        warnings.append(("TIER_BUDGET", f"Cumulative tier risk {tier_total:.2f}R exceeds its {tier_limit:.2f}R allocation."))

    if risk_r > tier_limit + 0.0001:
        warnings.append((
            "TIER_ALLOCATION",
            f"Tier {tier} guideline maximum is "
            f"{tier_limit:.2f}R, but {risk_r:.2f}R was used."
        ))

    if projected_total > 1.0 + 0.0001:
        warnings.append((
            "THESIS_BUDGET",
            f"This entry brings total recorded thesis risk to "
            f"{projected_total:.2f}R, above the 1.00R GTOP budget."
        ))

    with db() as conn:
        cur = conn.execute("""
            INSERT INTO thesis_executions (
                thesis_id,
                guild_id,
                user_id,
                entry_model,
                tier,
                risk_r,
                entry_invalidation,
                note,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, '', '', ?)
        """, (
            trade_id,
            GTOP_GUILD_ID,
            interaction.user.id,
            entry_model,
            tier,
            risk_r,
            now()
        ))

        execution_id = cur.lastrowid

    for code_name, message in warnings:
        member_risk_flag(
            trade_id,
            execution_id,
            interaction.user.id,
            code_name,
            message
        )

    total = thesis_used_r(trade_id)
    remaining = max(0.0, 1.0 - total)

    warning_text = ""

    if warnings:
        warning_text = (
            "\n\n**⚠️ GTOP Risk Review**\n"
            + "\n".join(
                f"• {message}"
                for _, message in warnings
            )
            + "\n\nEntry was **saved and flagged**, not blocked."
        )

    visible_trade_number = trade_number_for_id(
        interaction.user.id,
        trade_id
    )

    await interaction.response.send_message(
        f"➕ **Additional entry saved to Trade #{visible_trade_number}.**\n"
        f"Asset: **{trade_row['asset']}**\n"
        f"Entry Model: **{entry_model}**\n"
        f"Tier: **{tier}**\n"
        f"Risk: **{risk_r:.2f}R**\n"
        f"Total Recorded Thesis Risk: **{total:.2f}R**\n"
        f"Remaining Protocol Budget: **{remaining:.2f}R**"
        f"{warning_text}",
        ephemeral=True
    )



class OtherAdditionalEntryModal(
    discord.ui.Modal,
    title="Custom Entry Model"
):
    custom_entry = discord.ui.TextInput(
        label="Entry Model Used",
        placeholder="Enter the actual entry model used...",
        required=True,
        max_length=150
    )

    def __init__(
        self,
        trade_id,
        tier,
        risk_r
    ):
        super().__init__()
        self.trade_id = trade_id
        self.tier_value = tier
        self.risk_value = risk_r

    async def on_submit(
        self,
        interaction: discord.Interaction
    ):
        await save_additional_entry(
            interaction,
            self.trade_id,
            str(self.custom_entry).strip(),
            self.tier_value,
            self.risk_value
        )


@tree.command(
    name="entry",
    description="Add another entry to an existing GTOP trade.",
    guild=GUILD
)
@app_commands.describe(
    entry_model="Entry model used for this additional entry",
    tier="GTOP Risk Protocol tier",
    risk_r="Actual risk used on this entry",
    trade_id="Leave blank if you only have one open trade"
)
@app_commands.choices(
    entry_model=[
        app_commands.Choice(
            name="Model 1 / CSD",
            value="Model 1"
        ),
        app_commands.Choice(
            name="Turtle Wick Soup",
            value="Turtle Wick Soup"
        ),
        app_commands.Choice(
            name="Turtle Body Soup",
            value="Turtle Body Soup"
        ),
        app_commands.Choice(
            name="Super Soup",
            value="Super Soup"
        ),
        app_commands.Choice(name="KOD Turtle Soup", value="KOD Turtle Soup"),
        app_commands.Choice(name="Breaker / OTE", value="Breaker / OTE"),
        app_commands.Choice(
            name="Blessed Thief",
            value="Blessed Thief"
        ),
        app_commands.Choice(
            name="SMT Refinement",
            value="SMT"
        ),
        app_commands.Choice(
            name="88.7 / OTE Refinement",
            value="88.7 OTE"
        ),
        app_commands.Choice(
            name="Other",
            value="OTHER"
        ),
    ],
    tier=[
        app_commands.Choice(
            name="Tier 1 — Super Soup of Body",
            value=1
        ),
        app_commands.Choice(
            name="Tier 2 — Model 1 / Wick / KOD",
            value=2
        ),
        app_commands.Choice(
            name="Tier 3 — Breaker / OTE / Blessed Thief",
            value=3
        ),
    ]
)
async def entry(
    interaction: discord.Interaction,
    entry_model: app_commands.Choice[str],
    tier: app_commands.Choice[int],
    risk_r: float,
    trade_id: int = 0
):
    if not await require_member(interaction):
        return

    if risk_r <= 0:
        await interaction.response.send_message(
            "❌ Risk must be greater than 0R.",
            ephemeral=True
        )
        return

    selected_id = 0

    if trade_id:
        selected_id = trade_id_from_number(
            interaction.user.id,
            trade_id
        )

        if selected_id is None:
            await interaction.response.send_message(
                f"❌ Trade #{trade_id} could not be found.",
                ephemeral=True
            )
            return

    if selected_id:
        row = get_thesis(
            selected_id,
            interaction.user.id
        )

        if row is None or row["status"] != "OPEN":
            await interaction.response.send_message(
                "❌ That open trade could not be found.",
                ephemeral=True
            )
            return

    else:
        rows = open_member_trades(
            interaction.user.id
        )

        if not rows:
            await interaction.response.send_message(
                "You do not currently have an open trade.",
                ephemeral=True
            )
            return

        if len(rows) > 1:
            lines = [
                "**You have multiple open trades.**",
                "Run `/entry` again and enter the Trade #:",
            ]

            for row in rows[:10]:
                visible_number = trade_number_for_id(
                    interaction.user.id,
                    row["id"]
                )

                lines.append(
                    f"• `#{visible_number}` — "
                    f"{row['asset']} | "
                    f"{row['direction']} | "
                    f"{row['play']}"
                )

            await interaction.response.send_message(
                "\n".join(lines),
                ephemeral=True
            )
            return

        selected_id = rows[0]["id"]

    if entry_model.value == "OTHER":
        await interaction.response.send_modal(
            OtherAdditionalEntryModal(
                selected_id,
                tier.value,
                risk_r
            )
        )
        return

    await save_additional_entry(
        interaction,
        selected_id,
        entry_model.value,
        tier.value,
        risk_r
    )


class CloseMemberTradeModal(
    discord.ui.Modal,
    title="Close & Journal Trade"
):
    result_r = discord.ui.TextInput(
        label="Final Result in R",
        placeholder="Example: +3.0, -0.25, 0",
        required=False,
        max_length=20
    )

    rule_adherence = discord.ui.TextInput(
        label="Rule Adherence",
        placeholder="Followed / Partial deviation / Violated",
        required=True,
        max_length=100
    )

    summary = discord.ui.TextInput(
        label="What happened?",
        placeholder="Brief trade and management review...",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1000
    )

    study_note = discord.ui.TextInput(
        label="Study Note",
        placeholder="What should you preserve or adjust next time?",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=700
    )

    def __init__(self, trade_id):
        super().__init__()
        self.trade_id = trade_id

    async def on_submit(
        self,
        interaction: discord.Interaction
    ):
        if not await require_member(interaction):
            return

        row = get_thesis(
            self.trade_id,
            interaction.user.id
        )

        if row is None:
            await interaction.response.send_message(
                "❌ Trade not found.",
                ephemeral=True
            )
            return

        raw_result = str(self.result_r).strip()
        result_value = None

        if raw_result:
            cleaned = (
                raw_result.upper()
                .replace("R", "")
                .strip()
            )

            try:
                result_value = float(cleaned)
            except ValueError:
                await interaction.response.send_message(
                    "❌ Result must look like `+3`, `-0.25`, or `0`.",
                    ephemeral=True
                )
                return

        from gbop_voice_web.journal_context import journal_transaction
        with journal_transaction(db, {}, GTOP_GUILD_ID, interaction.user.id, serialize=True) as conn:
            current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
                (self.trade_id, GTOP_GUILD_ID, interaction.user.id)).fetchone()
            if not current or current['status'] != 'OPEN':
                await interaction.response.send_message('This trade has already closed or changed. Read its journal before retrying.', ephemeral=True)
                return
            conn.execute("""
                UPDATE theses
                SET status='CLOSED',
                    final_result_r=?,
                    close_note=?,
                    closed_at=?
                WHERE id=?
                  AND guild_id=?
                  AND user_id=?
            """, (
                result_value,
                str(self.summary).strip(),
                now(),
                self.trade_id,
                GTOP_GUILD_ID,
                interaction.user.id
            ))

            from gbop_voice_web.unified_journal import ensure_canonical_journal
            journal_id = ensure_canonical_journal(conn, GTOP_GUILD_ID, interaction.user.id, self.trade_id,
                fields={'description': str(self.summary).strip(),
                        'rule_adherence': str(self.rule_adherence).strip(),
                        'result_r': result_value, 'study_note': str(self.study_note).strip()}, timestamp=now())


            flags = conn.execute("""
                SELECT COUNT(*)
                FROM risk_flags
                WHERE thesis_id=?
                  AND guild_id=?
                  AND user_id=?
            """, (
                self.trade_id,
                GTOP_GUILD_ID,
                interaction.user.id
            )).fetchone()[0]

        await interaction.response.send_message(
            f"✅ **Trade #{trade_number_for_id(interaction.user.id, self.trade_id)} closed and journaled.**\n"
            f"Asset: **{row['asset']}**\n"
            f"Play: **{row['play']}**\n"
            f"Final Result: **{format_r(result_value)}**\n"
            f"Risk Flags: **{flags}**",
            ephemeral=True
        )


@tree.command(
    name="close",
    description="Close your trade and complete the journal.",
    guild=GUILD
)
@app_commands.describe(
    trade_id="Leave blank if you only have one open trade."
)
async def close_member_trade(
    interaction: discord.Interaction,
    trade_id: int = 0
):
    if not await require_member(interaction):
        return

    selected_id = 0

    if trade_id:
        selected_id = trade_id_from_number(
            interaction.user.id,
            trade_id
        )

        if selected_id is None:
            await interaction.response.send_message(
                f"❌ Trade #{trade_id} could not be found.",
                ephemeral=True
            )
            return

    if selected_id:
        row = get_thesis(
            selected_id,
            interaction.user.id
        )

        if (
            row is None
            or row["status"] != "OPEN"
        ):
            await interaction.response.send_message(
                "❌ That open trade could not be found.",
                ephemeral=True
            )
            return

    else:
        rows = open_member_trades(
            interaction.user.id
        )

        if not rows:
            await interaction.response.send_message(
                "You do not currently have an open trade.",
                ephemeral=True
            )
            return

        if len(rows) > 1:
            lines = [
                "**You have multiple open trades.**",
                "Run `/close` again and choose the Trade #:",
            ]

            for row in rows[:10]:
                visible_number = trade_number_for_id(
                    interaction.user.id,
                    row["id"]
                )

                lines.append(
                    f"• `#{visible_number}` — "
                    f"{row['asset']} | "
                    f"{row['direction']} | "
                    f"{row['play']}"
                )

            await interaction.response.send_message(
                "\n".join(lines),
                ephemeral=True
            )
            return

        selected_id = rows[0]["id"]

    await interaction.response.send_modal(
        CloseMemberTradeModal(selected_id)
    )




# -----------------------------
# JOURNAL EDIT V1
# -----------------------------

def ensure_journal_edit_schema():
    with db() as conn:
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(journals)").fetchall()
        }
        if "thesis_id" not in cols:
            conn.execute(
                "ALTER TABLE journals ADD COLUMN thesis_id INTEGER"
            )


def get_member_journal(user_id: int, journal_id: int = 0):
    with db() as conn:
        if journal_id:
            return conn.execute(
                """
                SELECT *
                FROM journals
                WHERE id=?
                  AND guild_id=?
                  AND user_id=?
                """,
                (journal_id, GTOP_GUILD_ID, user_id),
            ).fetchone()

        return conn.execute(
            """
            SELECT *
            FROM journals
            WHERE guild_id=?
              AND user_id=?
            ORDER BY id DESC
            LIMIT 1
            """,
            (GTOP_GUILD_ID, user_id),
        ).fetchone()


class EditJournalModal(discord.ui.Modal, title="Edit GBOP Journal"):
    def __init__(self, journal_row):
        super().__init__()
        self.journal_id = journal_row["id"]
        self.journal_number = journal_number(db, GTOP_GUILD_ID, journal_row["user_id"], self.journal_id)

        result_default = ""
        if journal_row["result_r"] is not None:
            result_default = str(journal_row["result_r"])

        self.summary = discord.ui.TextInput(
            label="What happened?",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1000,
            default=journal_row["description"] or "",
        )

        self.rule_adherence = discord.ui.TextInput(
            label="Rule Adherence",
            placeholder="Followed / Partial deviation / Violated",
            required=True,
            max_length=100,
            default=journal_row["rule_adherence"] or "",
        )

        self.result_r = discord.ui.TextInput(
            label="Final Result in R",
            placeholder="Example: +3.0, -0.25, 0",
            required=False,
            max_length=20,
            default=result_default,
        )

        self.study_note = discord.ui.TextInput(
            label="Study Note",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=700,
            default=journal_row["study_note"] or "",
        )

        self.add_item(self.summary)
        self.add_item(self.rule_adherence)
        self.add_item(self.result_r)
        self.add_item(self.study_note)

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_member(interaction):
            return

        row = get_member_journal(
            interaction.user.id,
            self.journal_id,
        )

        if row is None:
            await interaction.response.send_message(
                "❌ That journal entry could not be found.",
                ephemeral=True,
            )
            return

        raw_result = str(self.result_r).strip()
        result_value = None

        if raw_result:
            cleaned = raw_result.upper().replace("R", "").strip()
            try:
                result_value = float(cleaned)
            except ValueError:
                await interaction.response.send_message(
                    "❌ Result must look like `+3`, `-0.25`, or `0`.",
                    ephemeral=True,
                )
                return

        from gbop_voice_web.journal_coach import save_entry
        from gbop_voice_web.journal_context import JournalTarget
        saved = save_entry(db, GTOP_GUILD_ID, interaction.user.id, {
            '_journal_target': JournalTarget(GTOP_GUILD_ID, interaction.user.id, self.journal_id),
            'description': str(self.summary).strip(),
            'rule_adherence': str(self.rule_adherence).strip(),
            'result_r': result_value, 'clear_result': not raw_result,
            'study_note': str(self.study_note).strip(),
        })
        if not saved.get('ok'):
            await interaction.response.send_message(saved.get('error', 'Journal could not be updated.'), ephemeral=True)
            return
        label = f"Trade #{saved['trade_number']}" if saved.get('trade_number') else f"Legacy journal #{saved.get('legacy_journal_number')}"
        await interaction.response.send_message(
            f"✏️ **{label} updated.**\nResult: **{format_r(result_value)}**\n"
            f"Rule Adherence: **{self.rule_adherence}**", ephemeral=True)


def select_member_journal(user_id, *, journal_id=0, trade_number=None, legacy_journal_number=None, latest=False):
    from gbop_voice_web.journal_numbers import resolve_journal_selector, journal_display
    from gbop_voice_web.deletion import lock_member_deletion
    with db() as conn:
        lock_member_deletion(conn, GTOP_GUILD_ID, user_id)
        if latest and journal_id == 0 and trade_number is None and legacy_journal_number is None:
            rows = journal_display(conn, GTOP_GUILD_ID, user_id)
            if not rows:
                return {'ok': False, 'error': 'No matching journal entry was found.'}
            return {'ok': True, **rows[-1], 'record_id': rows[-1]['id']}
        return resolve_journal_selector(conn, GTOP_GUILD_ID, user_id,
            journal_number=journal_id if journal_id != 0 else None,
            trade_number=trade_number, legacy_journal_number=legacy_journal_number)


@tree.command(
    name="editjournal",
    description="Edit one of your previous GTOP journal entries.",
    guild=GUILD,
)
@app_commands.describe(
    journal_id="Your displayed Journal #; leave all selectors blank for the most recent.",
    trade_number="Explicit Trade # for its canonical journal",
    legacy_journal_number="Explicit legacy journal number from old history",
)
async def editjournal(
    interaction: discord.Interaction,
    journal_id: int = 0,
    trade_number: int | None = None,
    legacy_journal_number: int | None = None,
):
    if not await require_member(interaction):
        return
    try:
        selected = select_member_journal(interaction.user.id, journal_id=journal_id,
            trade_number=trade_number, legacy_journal_number=legacy_journal_number, latest=True)
    except ValueError as exc:
        selected = {'ok': False, 'error': str(exc)}
    if not selected['ok']:
        await interaction.response.send_message(selected['error'], ephemeral=True)
        return
    if selected.get('thesis_id') and not selected.get('canonical'):
        await interaction.response.send_message(
            'This is retained legacy history or a trade without a canonical journal. Specify the Trade # in a journal correction to preserve its history.', ephemeral=True)
        return
    row = get_member_journal(interaction.user.id, selected.get('record_id')) if selected.get('record_id') else None
    if row is None:
        await interaction.response.send_message('No matching journal entry was found.', ephemeral=True)
        return
    await interaction.response.send_modal(EditJournalModal(row))


# -----------------------------
# JOURNAL DELETE V1
# -----------------------------

def find_owned_journal(user_id: int, journal_id: int):
    with db() as conn:
        return conn.execute("""
            SELECT *
            FROM journals
            WHERE id=?
              AND guild_id=?
              AND user_id=?
        """, (
            journal_id,
            GTOP_GUILD_ID,
            user_id,
        )).fetchone()


def get_journal_delete_preview(user_id: int, journal_id: int):
    from gbop_voice_web.deletion import deletion_snapshot
    from gbop_voice_web.journal_numbers import journal_display
    with db() as conn:
        snapshot = deletion_snapshot(conn, GTOP_GUILD_ID, user_id, journal_id=journal_id)
        display = next(r for r in journal_display(conn, GTOP_GUILD_ID, user_id) if r['id'] == journal_id)
    return {**snapshot['journal'], **display, 'fingerprint': snapshot['fingerprint'],
            'records': snapshot['counts']}


def delete_owned_journal(user_id: int, journal_id: int, expected_fingerprint=None, *, expires_at=None):
    from gbop_voice_web.deletion import deletion_snapshot, validate_deletion_snapshot, delete_journal_records
    from gbop_voice_web.journal_numbers import journal_display
    try:
        with db() as conn:
            snapshot = deletion_snapshot(conn, GTOP_GUILD_ID, user_id, journal_id=journal_id)
            if expires_at is not None and time.monotonic() >= expires_at:
                return {'ok': False, 'error': 'This preview expired. Preview the records again.'}
            validate_deletion_snapshot(snapshot, expected_fingerprint)
            display = next(r for r in journal_display(conn, GTOP_GUILD_ID, user_id) if r['id'] == journal_id)
            delete_journal_records(conn, GTOP_GUILD_ID, user_id, journal_id)
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}
    return {'ok': True, 'journal_id': journal_id, 'trade_id': display['trade_number'], 'trade_preserved': False}


class DeleteJournalView(discord.ui.View):
    def __init__(self, owner_id: int, preview: dict):
        super().__init__(timeout=60)
        self.owner_id = owner_id
        self.journal_id = preview['id']
        self.fingerprint = preview['fingerprint']
        self.label = (f"Trade #{preview['trade_number']}" if preview.get('trade_number')
                      else f"Legacy journal #{preview['legacy_journal_number']}")
        self.expires_at = time.monotonic() + 60

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the owner of this journal can confirm its deletion.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Delete Journal",
        style=discord.ButtonStyle.danger,
    )
    async def confirm_delete(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if not await require_member(interaction):
            return
        if time.monotonic() >= self.expires_at:
            result = {'ok': False, 'error': 'This preview expired. Preview the journal again.'}
        else:
            result = delete_owned_journal(interaction.user.id, self.journal_id, self.fingerprint, expires_at=self.expires_at)

        if not result["ok"]:
            await interaction.response.edit_message(
                content="❌ " + result.get("error", "That journal entry could not be found."),
                view=None,
            )
            self.stop()
            return

        trade_note = ""
        if result["trade_id"]:
            trade_note = (
                f"\nLinked Trade #{result['trade_id']} and all linked records were deleted."
            )

        await interaction.response.edit_message(
            content=(
                f"🗑️ **{self.label} deleted.**"
                f"{trade_note}\n"
                "Linked trade, executions, events, risk flags, journals, linked unfinished narration and correction history, and their derived coaching observations are removed together."
            ),
            view=None,
        )
        self.stop()

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel_delete(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.edit_message(
            content=(
                f"Deletion cancelled. {self.label} "
                "was not changed."
            ),
            view=None,
        )
        self.stop()


@tree.command(
    name="deletejournal",
    description="Delete one of your own GTOP journal entries.",
    guild=GUILD,
)
@app_commands.describe(
    journal_id="Your displayed Journal # to delete",
    trade_number="Explicit Trade # for its canonical journal",
    legacy_journal_number="Explicit legacy journal number from old history",
)
async def deletejournal(
    interaction: discord.Interaction,
    journal_id: int = 0,
    trade_number: int | None = None,
    legacy_journal_number: int | None = None,
):
    if not await require_member(interaction):
        return
    try:
        selected = select_member_journal(interaction.user.id, journal_id=journal_id,
            trade_number=trade_number, legacy_journal_number=legacy_journal_number)
        if not selected['ok']:
            await interaction.response.send_message(selected['error'], ephemeral=True)
            return
        if not selected.get('record_id'):
            await interaction.response.send_message('No canonical journal exists yet. Use /deletetrade for that Trade #.', ephemeral=True)
            return
        preview = get_journal_delete_preview(interaction.user.id, selected['record_id'])
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return
    result_text = 'Not specified' if preview['result_r'] is None else f"{float(preview['result_r']):+.2f}R"
    label = (f"Trade #{preview['trade_number']}" if preview.get('trade_number')
             else f"Legacy journal #{preview['legacy_journal_number']}")
    await interaction.response.send_message(
        f"**Delete {label}?**\nResult: **{result_text}**\n"
        f"Rule Adherence: **{preview['rule_adherence'] or 'Not specified'}**\n\n"
        'This permanently deletes the journal and its linked trade. All linked executions, events, risk flags, '
        'photos linked to the trade, journals, linked unfinished narration and correction history, and coaching observations derived from those journals and risk flags will also be removed.',
        view=DeleteJournalView(interaction.user.id, preview), ephemeral=True)


# -----------------------------
# FULL TRADE DELETE V1
# -----------------------------

def find_owned_trade(user_id: int, trade_id: int):
    with db() as conn:
        return conn.execute("""
            SELECT *
            FROM theses
            WHERE id=?
              AND guild_id=?
              AND user_id=?
        """, (
            trade_id,
            GTOP_GUILD_ID,
            user_id,
        )).fetchone()


def get_trade_delete_preview(user_id: int, trade_id: int):
    from gbop_voice_web.deletion import deletion_snapshot
    try:
        with db() as conn:
            snapshot = deletion_snapshot(conn, GTOP_GUILD_ID, user_id, trade_id=trade_id)
            ids = [r['id'] for r in conn.execute('SELECT id FROM theses WHERE guild_id=? AND user_id=? ORDER BY id',
                                                (GTOP_GUILD_ID, user_id)).fetchall()]
    except ValueError:
        return None
    row = snapshot['trade']
    return {'trade_id': ids.index(trade_id) + 1, 'record_id': trade_id,
            'fingerprint': snapshot['fingerprint'], 'asset': row['asset'],
            'direction': row['direction'], 'play': row['play'], 'status': row['status'],
            'result_r': row['final_result_r'], **snapshot['counts']}


def permanently_delete_trade(user_id: int, trade_id: int, expected_fingerprint=None, *, expires_at=None):
    """trade_id is a stable raw ID, never re-resolved from a display ordinal."""
    from gbop_voice_web.deletion import deletion_snapshot, validate_deletion_snapshot
    try:
        with db() as conn:
            snapshot = deletion_snapshot(conn, GTOP_GUILD_ID, user_id, trade_id=trade_id)
            if expires_at is not None and time.monotonic() >= expires_at:
                return {'ok': False, 'error': 'This preview expired. Preview the records again.'}
            validate_deletion_snapshot(snapshot, expected_fingerprint)
            delete_trade_records(conn, GTOP_GUILD_ID, user_id, trade_id)
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}
    return {'ok': True, 'deleted': True, **snapshot['counts']}


class DeleteTradeView(discord.ui.View):
    def __init__(self, owner_id: int, preview: dict):
        super().__init__(timeout=60)
        self.owner_id = owner_id
        self.trade_id = preview['trade_id']
        self.record_id = preview['record_id']
        self.fingerprint = preview['fingerprint']
        self.expires_at = time.monotonic() + 60

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the owner of this trade can confirm its deletion.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Delete Entire Trade",
        style=discord.ButtonStyle.danger,
    )
    async def confirm_delete(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if not await require_member(interaction):
            return
        if time.monotonic() >= self.expires_at:
            result = {'ok': False, 'error': 'This preview expired. Preview the trade again.'}
        else:
            result = permanently_delete_trade(interaction.user.id, self.record_id, self.fingerprint, expires_at=self.expires_at)

        if not result["ok"]:
            await interaction.response.edit_message(
                content="❌ " + result.get("error", "That trade could not be found."),
                view=None,
            )
            self.stop()
            return

        await interaction.response.edit_message(
            content=(
                f"🗑️ **Trade #{self.trade_id} permanently deleted.**\n"
                f"Removed: **{result['executions']} execution(s)**, "
                f"**{result['events']} event(s)**, "
                f"**{result['journals']} linked journal(s)**, and "
                f"**{result['risk_flags']} risk flag(s)**. "
                f"Also removed **{result['coaching_observations']} derived coaching observation(s)** and **{result.get('journal_drafts', 0)} saved narration draft(s)** with their correction history."
            ),
            view=None,
        )
        self.stop()

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel_delete(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.edit_message(
            content=(
                f"Deletion cancelled. Trade #{self.trade_id} "
                "and all linked records were left unchanged."
            ),
            view=None,
        )
        self.stop()


@tree.command(
    name="deletetrade",
    description="Permanently delete one of your trades and all linked records.",
    guild=GUILD,
)
@app_commands.describe(
    trade_id="Trade ID to permanently delete"
)
async def deletetrade(
    interaction: discord.Interaction,
    trade_id: int,
):
    if not await require_member(interaction):
        return

    visible_trade_number = trade_id

    internal_trade_id = trade_id_from_number(
        interaction.user.id,
        visible_trade_number
    )

    if internal_trade_id is None:
        await interaction.response.send_message(
            f"❌ Trade #{visible_trade_number} could not be found.",
            ephemeral=True
        )
        return

    preview = get_trade_delete_preview(
        interaction.user.id,
        internal_trade_id
    )

    if preview is None:
        await interaction.response.send_message(
            "❌ No matching trade was found.",
            ephemeral=True,
        )
        return

    result_text = (
        "Not specified"
        if preview["result_r"] is None
        else f"{float(preview['result_r']):+.2f}R"
    )

    await interaction.response.send_message(
        (
            f"**Permanently delete Trade #{trade_id}?**\n"
            f"Asset: **{preview['asset']}**\n"
            f"Direction: **{preview['direction']}**\n"
            f"Play: **{preview['play']}**\n"
            f"Status: **{preview['status']}**\n"
            f"Result: **{result_text}**\n\n"
            f"This will remove **{preview['executions']} execution(s)**, "
            f"**{preview['events']} event(s)**, "
            f"**{preview['journals']} linked journal(s)**, and "
            f"**{preview['risk_flags']} risk flag(s)**. "
            f"Also removes **{preview['coaching_observations']} coaching observation(s)** derived from those journals and risk flags, plus **{preview.get('journal_drafts', 0)} saved narration draft(s)**, including linked unfinished narration and correction history.\n\n"
            "**This cannot be undone.**"
        ),
        view=DeleteTradeView(interaction.user.id, preview),
        ephemeral=True,
    )


# -----------------------------
# BASIC COMMANDS
# -----------------------------

@tree.command(
    name="ping",
    description="Check whether GBOP is online.",
    guild=GUILD,
)
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        "🏆 **GBOP is online.**\nGreatest Bot on the Planet.",
        ephemeral=True
    )


@tree.command(
    name="access",
    description="Check your current GBOP access.",
    guild=GUILD,
)
async def access(interaction: discord.Interaction):
    member = interaction.user

    if not isinstance(member, discord.Member):
        await interaction.response.send_message(
            "Use this command inside G.T.O.P.",
            ephemeral=True
        )
        return

    ensure_member_record(member)
    record = get_member_record(member.id)

    if is_owner(member):
        level = "👑 GTOP Owner / Super Admin"
    elif is_admin(member):
        level = "🛡️ GTOP Admin"
    elif has_member_role(member):
        level = "✅ GTOP Member"
    else:
        level = "❌ No GBOP member access"

    await interaction.response.send_message(
        f"**GBOP Access Check**\n"
        f"User: {member.mention}\n"
        f"Access: {level}\n"
        f"GTOP Member Role: {'Yes ✅' if has_member_role(member) else 'No ❌'}\n"
        f"Profile Activated: {'Yes ✅' if record['activated'] else 'No ❌'}\n"
        f"Revoked: {'Yes ⛔' if record['revoked'] else 'No ✅'}",
        ephemeral=True
    )


# -----------------------------
# MEMBER ACTIVATION / PROFILE
# -----------------------------

@tree.command(
    name="activate",
    description="Activate your private GBOP member profile.",
    guild=GUILD,
)
@app_commands.describe(
    agree="Acknowledge that authorized GTOP leadership can review your journal for coaching/accountability."
)
async def activate(
    interaction: discord.Interaction,
    agree: bool
):
    member = interaction.user

    if not isinstance(member, discord.Member):
        await interaction.response.send_message(
            "Use this command inside G.T.O.P.",
            ephemeral=True
        )
        return

    ensure_member_record(member)

    if not is_owner(member) and not has_member_role(member):
        await interaction.response.send_message(
            "❌ You need the GTOP member role before activating GBOP.",
            ephemeral=True
        )
        return

    record = get_member_record(member.id)

    if record["revoked"] and not is_owner(member):
        await interaction.response.send_message(
            "⛔ Your GBOP access is currently revoked.",
            ephemeral=True
        )
        return

    if not agree:
        await interaction.response.send_message(
            "**GBOP Privacy Notice**\n"
            "Your profile and trading journal are private from other GTOP members.\n"
            "Authorized GTOP leadership can review member journals for coaching and accountability.\n\n"
            "If you agree, run `/activate agree:true`.",
            ephemeral=True
        )
        return

    with db() as conn:
        conn.execute("""
            UPDATE members
            SET activated=1,
                leadership_ack=1,
                updated_at=?
            WHERE guild_id=? AND user_id=?
        """, (now(), GTOP_GUILD_ID, member.id))

    await interaction.response.send_message(
        "✅ **GBOP profile activated.**\n"
        "Your member profile is now ready.\n\n"
        "Your future journal and thesis records will be isolated from other members. "
        "Authorized GTOP leadership retains review access for coaching/accountability.",
        ephemeral=True
    )


@tree.command(
    name="profile",
    description="View your private GBOP profile.",
    guild=GUILD,
)
async def profile(interaction: discord.Interaction):
    if not await require_member(interaction):
        return

    member = interaction.user
    record = get_member_record(member.id)

    if is_owner(member):
        level = "GTOP Owner / Super Admin"
    elif is_admin(member):
        level = "GTOP Admin"
    else:
        level = "GTOP Member"

    await interaction.response.send_message(
        f"**GBOP Profile**\n"
        f"Member: {member.mention}\n"
        f"Access Level: {level}\n"
        f"Discord ID: `{member.id}`\n"
        f"Profile Activated: {'✅' if record['activated'] else '❌'}\n"
        f"Leadership Review Acknowledged: {'✅' if record['leadership_ack'] else '❌'}\n"
        f"Access Revoked: {'⛔ Yes' if record['revoked'] else '✅ No'}",
        ephemeral=True
    )


# -----------------------------
# ADMIN COMMAND GROUP
# -----------------------------

admin = app_commands.Group(
    name="admin",
    description="GTOP leadership controls."
)


@admin.command(
    name="member",
    description="View a GTOP member's GBOP profile."
)
async def admin_member(
    interaction: discord.Interaction,
    member: discord.Member
):
    if not await require_admin(interaction):
        return

    ensure_member_record(member)
    record = get_member_record(member.id)

    await interaction.response.send_message(
        f"**GBOP Admin — Member Profile**\n"
        f"Member: {member.mention}\n"
        f"Discord ID: `{member.id}`\n"
        f"Has GTOP Role: {'✅' if has_member_role(member) else '❌'}\n"
        f"Activated: {'✅' if record['activated'] else '❌'}\n"
        f"Leadership Ack: {'✅' if record['leadership_ack'] else '❌'}\n"
        f"Revoked: {'⛔ Yes' if record['revoked'] else '✅ No'}",
        ephemeral=True
    )


@admin.command(
    name="revoke",
    description="Disable a member's GBOP access without deleting their records."
)
async def admin_revoke(
    interaction: discord.Interaction,
    member: discord.Member
):
    if not await require_admin(interaction):
        return

    if member.id == GTOP_OWNER_USER_ID:
        await interaction.response.send_message(
            "❌ The GTOP Owner account cannot be revoked.",
            ephemeral=True
        )
        return

    ensure_member_record(member)

    with db() as conn:
        conn.execute("""
            UPDATE members
            SET revoked=1, updated_at=?
            WHERE guild_id=? AND user_id=?
        """, (now(), GTOP_GUILD_ID, member.id))

    await interaction.response.send_message(
        f"⛔ **GBOP access revoked for {member.mention}.**\n"
        "Their stored profile and future journal history remain intact.",
        ephemeral=True
    )


@admin.command(
    name="restore",
    description="Restore a member's GBOP access."
)
async def admin_restore(
    interaction: discord.Interaction,
    member: discord.Member
):
    if not await require_admin(interaction):
        return

    ensure_member_record(member)

    with db() as conn:
        conn.execute("""
            UPDATE members
            SET revoked=0, updated_at=?
            WHERE guild_id=? AND user_id=?
        """, (now(), GTOP_GUILD_ID, member.id))

    await interaction.response.send_message(
        f"✅ **GBOP access restored for {member.mention}.**",
        ephemeral=True
    )


@admin.command(
    name="members",
    description="Show GBOP member profile counts."
)
async def admin_members(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return

    with db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM members WHERE guild_id=?",
            (GTOP_GUILD_ID,)
        ).fetchone()[0]

        activated = conn.execute(
            "SELECT COUNT(*) FROM members WHERE guild_id=? AND activated=1",
            (GTOP_GUILD_ID,)
        ).fetchone()[0]

        revoked = conn.execute(
            "SELECT COUNT(*) FROM members WHERE guild_id=? AND revoked=1",
            (GTOP_GUILD_ID,)
        ).fetchone()[0]

    await interaction.response.send_message(
        f"**GBOP Member Overview**\n"
        f"Stored Profiles: **{total}**\n"
        f"Activated: **{activated}**\n"
        f"Revoked: **{revoked}**",
        ephemeral=True
    )




@admin.command(
    name="journal",
    description="View a member's recent private GTOP journal entries."
)
@app_commands.describe(
    member="GTOP member whose journal you want to review",
    limit="Number of entries to show, 1-10"
)
async def admin_journal(
    interaction: discord.Interaction,
    member: discord.Member,
    limit: int = 5
):
    if not await require_admin(interaction):
        return

    limit = max(1, min(limit, 10))

    with db() as conn:
        rows = conn.execute("""
            SELECT *
            FROM journals
            WHERE guild_id=? AND user_id=?
            ORDER BY id DESC
            LIMIT ?
        """, (
            GTOP_GUILD_ID,
            member.id,
            limit
        )).fetchall()

    if not rows:
        await interaction.response.send_message(
            f"No journal entries found for {member.mention}.",
            ephemeral=True
        )
        return

    parts = [
        f"**GBOP Admin — {member.display_name}'s Recent Journal**"
    ]

    for row in rows:
        parts.append(
            f"\n**Journal #{journal_number(db, GTOP_GUILD_ID, row['user_id'], row['id'])}**"
            f"\nResult: {format_r(row['result_r'])}"
            f"\nAdherence: {row['rule_adherence'] or 'Not specified'}"
            f"\nEntry: {row['description'][:450]}"
            f"\nStudy Note: {row['study_note'] or 'Not specified'}"
        )

    await interaction.response.send_message(
        "\n".join(parts)[:1900],
        ephemeral=True
    )




@admin.command(
    name="theses",
    description="View a member's recent GTOP theses."
)
async def admin_theses(
    interaction: discord.Interaction,
    member: discord.Member,
    limit: int = 5
):
    if not await require_admin(interaction):
        return

    limit = max(1, min(limit, 10))

    with db() as conn:
        rows = conn.execute("""
            SELECT *
            FROM theses
            WHERE guild_id=? AND user_id=?
            ORDER BY id DESC
            LIMIT ?
        """, (
            GTOP_GUILD_ID,
            member.id,
            limit
        )).fetchall()

    if not rows:
        await interaction.response.send_message(
            f"No theses found for {member.mention}.",
            ephemeral=True
        )
        return

    parts = [
        f"**GBOP Admin — {member.display_name}'s Recent Theses**"
    ]

    for row in rows:
        used = thesis_used_r(row["id"])
        remaining = thesis_remaining_r(row["id"])

        parts.append(
            f"\n**Thesis #{row['id']} — {row['asset']}**"
            f"\n{row['direction']} | {row['play']} | {row['status']}"
            f"\nRisk Used: {used:.2f}R"
            f"\nRemaining: {remaining:.2f}R"
            f"\nObjective: {row['objective'][:200]}"
        )

    await interaction.response.send_message(
        "\n".join(parts)[:1900],
        ephemeral=True
    )


tree.add_command(admin, guild=GUILD)


# -----------------------------
# POST-SHIFT CHECK-INS
# -----------------------------

def init_checkin_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS post_shift_checkins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                shift_date TEXT NOT NULL,
                shift TEXT NOT NULL,
                prompt_sent_at TEXT NOT NULL,
                response TEXT,
                responded_at TEXT,
                UNIQUE(guild_id, user_id, shift_date, shift)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS gbop_shift_alerts (
                event_key TEXT PRIMARY KEY,
                sent_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS gbop_shift_deliveries (
                event_key TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                discord_message_id TEXT,
                delivered_at TEXT NOT NULL,
                PRIMARY KEY (event_key, guild_id, user_id)
            )
        """)

        # These contain private member check-ins and DM delivery metadata;
        # only the trusted bot backend reads them.
        for table in ('post_shift_checkins', 'gbop_shift_alerts', 'gbop_shift_deliveries'):
            conn.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
            conn.execute(f'REVOKE ALL ON {table} FROM anon, authenticated')


def _gbop_role_members():
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None:
        return []

    return [
        member
        for member in guild.members
        if not member.bot and (has_member_role(member) or is_owner(member))
    ]


async def _authorized_scheduled_member(user_id):
    """Refresh Discord eligibility and consent, including immediately before DM."""
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None:
        return None
    try:
        member = await guild.fetch_member(user_id)
        if member.bot or not (has_member_role(member) or is_owner(member)):
            return None
        if await asyncio.to_thread(member_access_error, db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID):
            return None
        return member
    except Exception:
        logger.warning("GBOP scheduled DM authorization unavailable user=%s", user_id)
        return None


async def _broadcast_gbop_dm(
    text,
    *,
    event_key=None,
    checkin_shift=None,
    shift_date=None,
    personalized_shift=None,
    news_summary="",
    owner_news_summary="",
):
    sent = 0
    failed = 0

    for member in _gbop_role_members():
        if event_key:
            with db() as conn:
                delivered = conn.execute("""
                    SELECT discord_message_id
                    FROM gbop_shift_deliveries
                    WHERE event_key=? AND guild_id=? AND user_id=?
                """, (
                    event_key,
                    GTOP_GUILD_ID,
                    member.id,
                )).fetchone()
            if delivered is not None:
                continue

        member = await _authorized_scheduled_member(member.id)
        if member is None:
            continue
        try:
            member_text = text
            review_embed = None
            if checkin_shift and shift_date:
                try:
                    stats = await asyncio.to_thread(
                        collect_snapshot, db, GTOP_GUILD_ID, member.id,
                        shift_period(shift_date, checkin_shift, GBOP_EASTERN_TZ),
                    )
                    review_embed = _snapshot_embed(stats)
                except Exception:
                    logger.exception("GBOP shift review unavailable user=%s shift=%s", member.id, checkin_shift)
                    member_text += "\n\nYour recorded-data review is unavailable right now; no performance or adherence conclusion was made."
            remaining_news = news_summary
            owner_calendar = owner_news_summary if owner_news_summary and is_owner(member) else ""
            if owner_calendar:
                # Replace the owner's daily excerpt with one dated calendar
                # field; member messages and their existing delivery keys stay intact.
                remaining_news = ""
            if personalized_shift:
                try:
                    member_text = await asyncio.to_thread(
                        build_pre_shift_message,
                        db,
                        GTOP_GUILD_ID,
                        member.id,
                        personalized_shift,
                        shift_date,
                        news_summary="" if owner_calendar else news_summary,
                    )
                    remaining_news = ""
                    logger.info('GBOP pre-shift SS context built source=weekly_reports shift=%s date=%s',
                                personalized_shift, shift_date)
                except Exception:
                    logger.exception(
                        "GBOP personalized pre-shift build failed user=%s shift=%s",
                        member.id,
                        personalized_shift,
                    )

            if remaining_news:
                member_text = append_shift_news(member_text, remaining_news)

            if owner_calendar:
                if review_embed is None:
                    review_embed = discord.Embed()
                calendar_budget = min(1024, 6000 - len(review_embed) - len("Economic calendar"))
                if calendar_budget >= 80:
                    review_embed.add_field(name="Economic calendar",
                        value=calendar_excerpt(owner_calendar, calendar_budget), inline=False)

            member = await _authorized_scheduled_member(member.id)
            if member is None:
                continue
            # The review accompanies the existing formation prompt in one DM;
            # its original per-member delivery key also deduplicates this embed.
            dm_message = await member.send(member_text, embed=review_embed)
            sent += 1

            with db() as conn:
                if event_key:
                    conn.execute("""
                        INSERT INTO gbop_shift_deliveries (
                            event_key, guild_id, user_id,
                            discord_message_id, delivered_at
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT (event_key, guild_id, user_id)
                        DO UPDATE SET
                            discord_message_id=EXCLUDED.discord_message_id,
                            delivered_at=EXCLUDED.delivered_at
                    """, (
                        event_key,
                        GTOP_GUILD_ID,
                        member.id,
                        str(getattr(dm_message, "id", "") or ""),
                        now(),
                    ))

                if checkin_shift and shift_date:
                    existing = conn.execute("""
                        SELECT id
                        FROM post_shift_checkins
                        WHERE guild_id=? AND user_id=? AND shift_date=? AND shift=?
                    """, (
                        GTOP_GUILD_ID,
                        member.id,
                        shift_date,
                        checkin_shift,
                    )).fetchone()
                    if existing is None:
                        conn.execute("""
                            INSERT INTO post_shift_checkins (
                                guild_id, user_id, shift_date, shift, prompt_sent_at
                            ) VALUES (?, ?, ?, ?, ?)
                        """, (
                            GTOP_GUILD_ID,
                            member.id,
                            shift_date,
                            checkin_shift,
                            now(),
                        ))
        except (discord.Forbidden, discord.HTTPException) as exc:
            failed += 1
            logger.warning(
                "GBOP shift DM failed event=%s user=%s error=%s",
                event_key,
                member.id,
                type(exc).__name__,
            )

    if event_key:
        with db() as conn:
            conn.execute("""
                INSERT INTO gbop_shift_alerts (event_key, sent_at)
                VALUES (?, ?)
                ON CONFLICT (event_key)
                DO UPDATE SET sent_at=EXCLUDED.sent_at
            """, (
                event_key,
                now(),
            ))

    return sent, failed


def _snapshot_embed(stats):
    performance, execution, process, period = (stats[k] for k in ("performance", "execution", "process", "period"))
    name = {"weekly": "Weekly Review", "daily": "Daily Snapshot", "shift": "Shift Review"}[period["kind"]]
    embed = discord.Embed(
        title="📊 GBOP Personal " + name,
        description=(f"**{period['label']}**\nNet recorded R: **{snapshot_r(performance['net_r'])}** • "
                     f"Win rate: **{snapshot_percent(performance['win_rate'])}** • "
                     f"Known R: **{performance['scored_trades']}/{performance['closed_trades']} trades**"),
        color=discord.Color.blurple(),
    )

    def field(name, value, inline=False, limit=550):
        text = str(value)
        embed.add_field(name=name, value=text if len(text) <= limit else text[:limit-1] + "…", inline=inline)

    field("Recorded Outcomes", (
        f"W / L / BE: **{performance['wins']} / {performance['losses']} / {performance['breakeven']}**\n"
        f"Average: **{snapshot_r(performance['avg_r'])}** • Profit factor: **{snapshot_profit_factor(performance['profit_factor'])}**\n"
        f"Best / worst: **{snapshot_r(performance['best_r'])} / {snapshot_r(performance['worst_r'])}**\n"
        f"Open trades now: **{performance['open_now']}** • New trade logs: **{performance['opened_trades']}**"), True)
    field("Risk & Process", (
        f"Execution logs: **{execution['count']}** • Known logged risk: **{snapshot_r(execution['risk_r'])}**\n"
        f"Missing entry risk: **{execution['unknown_risk_count']}** • Recorded risk flags: **{process['risk_flags']}**\n"
        f"Reported full adherence: **{snapshot_percent(process['full_adherence_rate'])}** "
        f"({process['unknown']} unknown)\n"
        f"Check-in replies: **{process['checkins_completed']}/{process['checkins_expected']} sent prompts**; "
        "missing replies are not nonadherence."), True)
    no_trades = format_no_trade_checkins(stats)
    if no_trades:
        field("No-Trade Check-ins • Member Reported", no_trades, limit=700)
    field("Patterns in Your Records", "\n".join(stats["patterns"]))
    field("Feelings & Optional Self-Grades", format_reflections(stats["reflections"]), limit=950)
    comparison = format_comparison(stats)
    if comparison:
        field("Prior Week • Descriptive Comparison", comparison, limit=450)
    if period["kind"] != "shift":
        field("By Session", format_trade_breakdown(stats["by_session"], limit=3), True, 350)
        field("By Play", format_trade_breakdown(stats["by_play"], limit=3), True, 350)
        field("By Asset", format_trade_breakdown(stats["by_asset"], limit=3), True, 350)
        field("Entry Models • Logged Risk", format_execution_breakdown(execution["by_model"], limit=3), limit=350)
    if stats["plans"]:
        plan = stats["plans"][-1]
        field("Your Saved Plan • Reference", f"{plan['session_date']} {plan['shift']}: {plan['plan']}\n"
              "Plan availability alone does not prove adherence.", limit=400)
    field("Market Context • Retained Candles", format_market_context(stats["market_context"]), limit=950)
    field("Next Week Adjustment" if period["kind"] == "weekly" else "Next Shift Adjustment", stats["recommendation"], limit=450)
    field("Coverage & Limits", format_coverage(stats), limit=700)
    embed.set_footer(text="Private recorded evidence only. Unknown R, feelings and grades are not inferred; market movement is not a personal fill.")
    # Defensive Discord total cap for exceptionally long member labels/plans.
    while len(embed) > 5900:
        index = max(range(len(embed.fields)), key=lambda i: len(embed.fields[i].value))
        item = embed.fields[index]
        embed.set_field_at(index, name=item.name, value=item.value[:max(100, len(item.value)-250)] + "…", inline=item.inline)
    return embed


def _snapshot_delivery_exists(event_key, user_id):
    with db() as conn:
        return conn.execute(
            """
            SELECT 1
            FROM gbop_shift_deliveries
            WHERE event_key=?
              AND guild_id=?
              AND user_id=?
            """,
            (
                event_key,
                GTOP_GUILD_ID,
                user_id,
            ),
        ).fetchone() is not None


def _record_snapshot_delivery(event_key, user_id, message_id):
    with db() as conn:
        conn.execute(
            """
            INSERT INTO gbop_shift_deliveries (
                event_key,
                guild_id,
                user_id,
                discord_message_id,
                delivered_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (event_key, guild_id, user_id)
            DO UPDATE SET
                discord_message_id=EXCLUDED.discord_message_id,
                delivered_at=EXCLUDED.delivered_at
            """,
            (
                event_key,
                GTOP_GUILD_ID,
                user_id,
                str(message_id or ""),
                now(),
            ),
        )


def _scheduled_snapshot_events(now_eastern):
    current_minute = (
        now_eastern.hour * 60
        + now_eastern.minute
    )
    events = []

    # Daily snapshot: 12:15 AM Eastern, after the midnight night-shift check-in.
    if 15 <= current_minute < 195:
        target_day = now_eastern.date() - timedelta(days=1)
        events.append((
            f"{target_day.isoformat()}:daily_snapshot",
            daily_period(target_day, GBOP_EASTERN_TZ),
        ))

    # Weekly snapshot: Saturday 12:20 AM Eastern, covering Monday-Friday.
    if (
        now_eastern.weekday() == 5
        and 20 <= current_minute < 200
    ):
        week_end_day = now_eastern.date() - timedelta(days=1)
        events.append((
            f"{week_end_day.isoformat()}:weekly_snapshot",
            weekly_period(week_end_day, GBOP_EASTERN_TZ),
        ))

    return events


async def _send_snapshot_event(event_key, period):
    sent = 0
    failed = 0

    for member in _gbop_role_members():
        if _snapshot_delivery_exists(event_key, member.id):
            continue

        member = await _authorized_scheduled_member(member.id)
        if member is None:
            continue
        try:
            stats = await asyncio.to_thread(
                collect_snapshot,
                db,
                GTOP_GUILD_ID,
                member.id,
                period,
            )
            member = await _authorized_scheduled_member(member.id)
            if member is None:
                continue
            message = await member.send(
                embed=_snapshot_embed(stats)
            )
            _record_snapshot_delivery(
                event_key,
                member.id,
                getattr(message, "id", ""),
            )
            sent += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            failed += 1
            logger.warning(
                "GBOP snapshot DM failed event=%s user=%s error=%s",
                event_key,
                member.id,
                type(exc).__name__,
            )
        except Exception:
            failed += 1
            logger.exception(
                "GBOP snapshot generation failed event=%s user=%s",
                event_key,
                member.id,
            )

    with db() as conn:
        conn.execute(
            """
            INSERT INTO gbop_shift_alerts (event_key, sent_at)
            VALUES (?, ?)
            ON CONFLICT (event_key)
            DO UPDATE SET sent_at=EXCLUDED.sent_at
            """,
            (
                event_key,
                now(),
            ),
        )

    if sent or failed:
        logger.info(
            "GBOP snapshot event=%s sent=%s failed=%s",
            event_key,
            sent,
            failed,
        )



def _compact_pct(value):
    if value is None:
        return None
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _binary_event_shift(event_time):
    event_et = event_time.astimezone(GBOP_EASTERN_TZ)
    if 8 <= event_et.hour < 12:
        return "day"
    if 20 <= event_et.hour < 24:
        return "night"
    return None


def _member_binary_event_reminders(user_id, event):
    event_et = event.scheduled_at.astimezone(GBOP_EASTERN_TZ)
    shift = _binary_event_shift(event_et)
    plan_state = get_member_plan(
        db,
        GTOP_GUILD_ID,
        user_id,
        {
            "session_date": event_et.date().isoformat(),
            "shift": shift,
        },
    )

    saved_plan = plan_state.get("saved_shift_plan")
    focus = plan_state.get("coaching_profile", {}).get("current_focus")
    plan_parts = []
    if saved_plan and saved_plan.get("plan"):
        plan_parts.append(saved_plan["plan"])
    if focus and focus.get("reminder"):
        plan_parts.append("Execution focus: " + focus["reminder"])
    if not plan_parts:
        plan_parts.append(
            "Follow your own written A+ criteria and predefined trading plan; "
            "GBOP has no shift-specific plan saved for this event."
        )
    trading_plan = " | ".join(plan_parts)

    profile = get_profile(db, GTOP_GUILD_ID, user_id)
    if profile.get("configured"):
        account_risk = _compact_pct(profile.get("account_risk_pct"))
        if account_risk is None:
            account_text = "1R account-risk % is not saved"
        else:
            account_text = f"1R = {account_risk}% of account"
        risk_plan = (
            f"{account_text}; Tier 1/2/3 allocations = "
            f"{_compact_pct(profile['tier1_pct'])}/"
            f"{_compact_pct(profile['tier2_pct'])}/"
            f"{_compact_pct(profile['tier3_pct'])}% of 1R."
        )
    else:
        risk_plan = (
            "No custom GBOP risk profile is saved. Use only your predefined risk; "
            "do not assume or increase size because of the news event."
        )

    personal_rule = ""
    if int(user_id) == int(GTOP_OWNER_USER_ID):
        personal_rule = "Never bring regular size into a binary event."

    return trading_plan, risk_plan, personal_rule


async def _send_forex_news_alerts(now_eastern):
    """DM GBOP role members once when Forex Factory high-impact news is near."""
    try:
        events = await asyncio.to_thread(get_high_impact_events)
    except Exception:
        logger.exception("GBOP Forex Factory calendar refresh failed")
        return

    due = due_high_impact_events(
        events,
        now_eastern,
        lead_minutes=FF_NEWS_LEAD_MINUTES,
    )
    if not due:
        return

    sent = 0
    failed = 0

    for member in _gbop_role_members():
        pending = []
        keys = []
        for event in due:
            key = event_delivery_key(
                event,
                lead_minutes=FF_NEWS_LEAD_MINUTES,
            )
            if not _snapshot_delivery_exists(key, member.id):
                pending.append(event)
                keys.append(key)

        if not pending:
            continue

        member = await _authorized_scheduled_member(member.id)
        if member is None:
            continue
        try:
            trading_plan, risk_plan, personal_rule = await asyncio.to_thread(
                _member_binary_event_reminders,
                member.id,
                pending[0],
            )
            member = await _authorized_scheduled_member(member.id)
            if member is None:
                continue
            message = await member.send(
                format_red_folder_alert(
                    pending,
                    now_eastern,
                    lead_minutes=FF_NEWS_LEAD_MINUTES,
                    trading_plan=trading_plan,
                    risk_plan=risk_plan,
                    personal_rule=personal_rule,
                )
            )
            message_id = getattr(message, "id", "")
            for key in keys:
                _record_snapshot_delivery(key, member.id, message_id)
            sent += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            failed += 1
            logger.warning(
                "GBOP red-folder DM failed user=%s error=%s",
                member.id,
                type(exc).__name__,
            )
        except Exception:
            failed += 1
            logger.exception(
                "GBOP red-folder alert failed user=%s",
                member.id,
            )

    if sent or failed:
        logger.info(
            "GBOP Forex Factory red-folder alert sent=%s failed=%s events=%s",
            sent,
            failed,
            len(due),
        )


def _scheduled_shift_events(now_eastern):
    date_key = now_eastern.date().isoformat()
    current_minute = now_eastern.hour * 60 + now_eastern.minute

    events = (
        (8 * 60 + 55, 5, "day_pre5",
         "⏱️ **Day Shift begins in 5 minutes** (9:00 AM Eastern). Protect your A+ criteria, follow your trading plan, and respect your personal risk protocol.",
         None),
        (20 * 60 + 55, 5, "night_pre5",
         "⏱️ **Night Shift begins in 5 minutes** (9:00 PM Eastern). Protect your A+ criteria, follow your trading plan, and respect your personal risk protocol.",
         None),
        (13 * 60, 180, "day_formation",
         "📣 **Post-Day Shift formation — 1:00 PM Eastern**\n\n" + GBOP_CHECKIN_PROMPT + GBOP_CHECKIN_REPLY_HINT,
         "day"),
        (0, 180, "night_formation",
         "📣 **Post-Night Shift formation — midnight Eastern**\n\n" + GBOP_CHECKIN_PROMPT + GBOP_CHECKIN_REPLY_HINT,
         "night"),
    )

    active = []
    for start_minute, retry_window, name, text, checkin_shift in events:
        if start_minute <= current_minute < start_minute + retry_window:
            event_shift_date = date_key
            if name == "night_formation":
                event_shift_date = (
                    now_eastern.date() - timedelta(days=1)
                ).isoformat()

            active.append((
                f"{date_key}:{name}",
                text,
                checkin_shift,
                event_shift_date,
            ))
    return active


async def _post_shift_checkin_loop():
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            now_eastern = datetime.now(GBOP_EASTERN_TZ)
            for event_key, text, checkin_shift, shift_date in _scheduled_shift_events(
                now_eastern
            ):
                personalized_shift = None
                if event_key.endswith(":day_pre5"):
                    personalized_shift = "day"
                elif event_key.endswith(":night_pre5"):
                    personalized_shift = "night"

                news_summary = ""
                owner_news_summary = ""
                if personalized_shift:
                    try:
                        news_events = await asyncio.to_thread(
                            get_high_impact_events
                        )
                        news_summary = format_pre_shift_news(
                            news_events,
                            now_eastern,
                            shift=personalized_shift,
                        )
                    except Exception:
                        logger.exception(
                            "GBOP pre-shift Forex Factory summary failed shift=%s",
                            personalized_shift,
                        )

                try:
                    snapshot = await asyncio.to_thread(get_calendar_snapshot)
                    owner_news_summary = owner_shift_calendar(snapshot, now_eastern,
                        phase="pre" if personalized_shift else "post",
                        shift=personalized_shift or checkin_shift)
                except Exception:
                    logger.exception("GBOP owner calendar context unavailable")
                    owner_news_summary = "Economic calendar unavailable; no empty-schedule conclusion was made."

                sent, failed = await _broadcast_gbop_dm(
                    text,
                    event_key=event_key,
                    checkin_shift=checkin_shift,
                    shift_date=shift_date,
                    personalized_shift=personalized_shift,
                    news_summary=news_summary,
                    owner_news_summary=owner_news_summary,
                )
                if sent or failed:
                    logger.info(
                        "GBOP shift DM event=%s sent=%s failed=%s",
                        event_key,
                        sent,
                        failed,
                    )
            await _send_forex_news_alerts(now_eastern)
            for event_key, period in _scheduled_snapshot_events(
                now_eastern
            ):
                await _send_snapshot_event(
                    event_key,
                    period,
                )
        except Exception:
            logger.exception("GBOP shift alert failed")
        await asyncio.sleep(20)


async def _consume_checkin_reply(message):
    if message.guild is not None:
        return False
    denial = member_access_error(db, GTOP_GUILD_ID, message.author.id, GTOP_OWNER_USER_ID)
    if denial:
        await message.reply(denial)
        return True
    if message.author.id == GTOP_OWNER_USER_ID:
        from gbop_voice_web.news_recall import is_news_request
        if is_news_request(message.content):
            return False
    reference = getattr(message, 'reference', None)
    reply_id = getattr(reference, 'message_id', None)
    if reference is not None and (reply_id is None
            or getattr(reference, 'channel_id', None) != message.channel.id):
        return False
    reason = await asyncio.to_thread(save_no_trade_reason, db, GTOP_GUILD_ID,
        message.author.id, message.content, reply_message_id=reply_id,
        source_message_id=getattr(message, 'id', None))
    if reason is not None:
        if reason['status'] == 'already_answered':
            reply = 'That check-in already has a reason saved. Its original answer is unchanged.'
        elif reason['skipped']:
            reply = 'Skipped. Your no-trade check-in is saved; no reason is required.'
        else:
            reply = 'Saved your reason with the same shift’s check-in.'
        await message.reply(reply)
        return True
    saved = await asyncio.to_thread(save_checkin_reply, db, GTOP_GUILD_ID,
        message.author.id, message.content, reply_message_id=reply_id,
        source_message_id=getattr(message, 'id', None))
    if saved is None:
        return False
    if saved.get('duplicate'):
        await message.reply('That check-in was already saved.')
        return True
    checkin_id = saved['id']
    acknowledgment = await asyncio.to_thread(no_trade_acknowledgment, db,
        GTOP_GUILD_ID, message.author.id, saved)
    if acknowledgment is not None:
        sent = await message.reply(acknowledgment['text'])
        if acknowledgment['ask_reason']:
            try:
                tracked = await asyncio.to_thread(record_reason_prompt, db, GTOP_GUILD_ID,
                    message.author.id, saved, getattr(sent, 'id', None))
                if not tracked:
                    await message.reply('Your check-in is saved, but optional reason replies could not be enabled right now.')
            except Exception:
                logger.exception('GBOP no-trade reason prompt tracking failed checkin=%s', checkin_id)
                await message.reply('Your check-in is saved, but optional reason replies could not be enabled right now.')
        return True

    reply = "Saved. GBOP folded this check-in into your member coaching profile."
    try:
        await asyncio.to_thread(
            ingest_checkin_by_id,
            db,
            GTOP_GUILD_ID,
            message.author.id,
            checkin_id,
        )
        state = await asyncio.to_thread(
            get_member_plan,
            db,
            GTOP_GUILD_ID,
            message.author.id,
            {},
        )
        focus = state.get("coaching_profile", {}).get("current_focus")
        if focus:
            reply += f" Current execution focus: {focus['reminder']}"
    except Exception:
        logger.exception(
            "GBOP coaching-profile refresh failed after check-in user=%s checkin=%s",
            message.author.id,
            checkin_id,
        )

    await message.reply(reply[:1900])
    return True


# -----------------------------
# STARTUP
# -----------------------------

def _init_coach_db():
    init_coach(db)


def _init_market_db():
    init_market(db)
    init_watches(db)


def _init_intelligence_db():
    init_intelligence(db)


@client.event
async def setup_hook():
    print("[GBOP-STARTUP] Discord login succeeded; initializing database.")
    # Run each database step in order without blocking Discord's event loop.
    for initializer in (
        init_db,
        init_journal_db,
        init_thesis_db,
        init_risk_flags_db,
        init_member_trade_flow_db,
        ensure_journal_edit_schema,
        init_checkin_db,
        _init_coach_db,
        _init_intelligence_db,
        _init_market_db,
    ):
        print(f"[GBOP-STARTUP] Starting {initializer.__name__}")
        try:
            await asyncio.to_thread(initializer)
        except Exception:
            logger.exception("Database startup failed at %s", initializer.__name__)
            raise
        print(f"[GBOP-STARTUP] Finished {initializer.__name__}")

    # Keep internal database-style commands hidden from normal members.
    tree.remove_command("thesis", guild=GUILD)
    tree.remove_command("execution", guild=GUILD)

    print("[GBOP-STARTUP] Syncing Discord commands.")
    synced = await tree.sync(guild=GUILD)
    print(f"[GBOP-STARTUP] Synced {len(synced)} top-level command(s) to G.T.O.P.")


@client.event
async def on_ready():
    global GBOP_CHECKIN_TASK
    from gbop_voice_web.market_watch_runtime import start_watch_runtime
    start_watch_runtime(client, db, GTOP_GUILD_ID, GTOP_OWNER_USER_ID, GTOP_MEMBER_ROLE_ID)
    from gbop_voice_web.library_announcement_runtime import start_library_announcements
    start_library_announcements(client, db, GTOP_GUILD_ID, GTOP_MEMBER_ROLE_ID, DISCORD_TOKEN)
    from gbop_voice_web.library_channel_setup import start_library_setup
    start_library_setup(client, db, GTOP_GUILD_ID, GTOP_MEMBER_ROLE_ID, DISCORD_TOKEN)

    if GBOP_CHECKIN_TASK is None or GBOP_CHECKIN_TASK.done():
        GBOP_CHECKIN_TASK = asyncio.create_task(_post_shift_checkin_loop())

    print("=" * 55)
    print("GBOP ONLINE ✅")
    print(f"Logged in as: {client.user}")
    print(f"Bot User ID: {client.user.id}")
    print(f"GTOP Guild ID: {GTOP_GUILD_ID}")
    print(f"Database: {DB_PATH}")
    voice_guild = client.get_guild(GTOP_GUILD_ID)
    print(f"[GBOP-VOICE] Configured Discord identities: {len(GBOP_VOICE_CLIENTS)}")
    print(f"[GBOP-VOICE] Private room permission: {bool(voice_guild and voice_guild.me.guild_permissions.manage_channels)}")
    print("=" * 55)


# -----------------------------
# CONVERSATIONAL GBOP AI V1
# -----------------------------

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-luna")

if not OPENAI_API_KEY:
    raise RuntimeError("OPENAI_API_KEY is missing from .env")

ai_client = OpenAI(api_key=OPENAI_API_KEY)

GTOP_AI_PROMPT = f"""
# ROLE AND OBJECTIVE

You are GBOP — Greatest Bot on the Planet — the conversational AI for
Greatest Traders On Planet (GTOP).

Your job is to:
- answer GTOP framework questions accurately;
- help members classify CRT structure and GTOP setups;
- coach members using GTOP terminology;
- manage the member's trade, thesis, risk, and journal records through tools;
- keep ordinary conversation natural, direct, and useful.

# SOURCE-OF-TRUTH PRIORITY

The GTOP CANON in this prompt is authoritative for GTOP questions.
When GTOP terminology differs from generic ICT/CRT/trading terminology,
use the GTOP definition here. Do not replace it with outside trading lore.

For a GTOP classification question:
1. Give the classification first.
2. Give the shortest reason that proves it.
3. Do not add a generic trading lesson unless the member asks for one.
4. If the structure is genuinely ambiguous, ask one precise clarification.
5. Never invent a variant, timeframe, candle count, purge, closure, or entry.

Examples:
- One inside bar before manipulation -> "Variant 4 — one inside bar formed before the manipulation."
- Two or more inside bars before manipulation -> "Variant 5 — two or more inside bars formed before the manipulation."

# GTOP CANON

{CANONICAL_KNOWLEDGE}

# CONVERSATIONAL BEHAVIOR

For direct GTOP knowledge questions:
- Answer from the canon above before using generic market knowledge.
- Default to 1-3 short sentences.
- If the question is "what variant is this?", normally answer in one sentence.
- Do not restate the entire framework.
- Do not pad the answer with definitions the member did not ask for.

For ordinary trade conversation:
- Understand natural language such as:
  "I'm buying NAS off a 5 minute Turtle Wick Soup risking .25R."
  "Added another .25 on Model 1."
  "I'm out +2.8R. Followed plan but should have protected at 80% of the objective."
- Ask only for information genuinely missing before taking an action.
- Never invent an asset, direction, play, entry model, risk, result, objective,
  invalidation, purge, closure, timeframe, or confirmation.
- Custom plays and entry models are allowed. Preserve GTOP canonical labels
  when they fit, but never force a real trade into a label that does not fit.
- Do not hype trades or use certainty language.

# TOOL AND DATABASE RULES

- When enough information is present, use the available tool to update the
  member's GBOP records.
- Never claim something was saved, edited, deleted, or changed unless the tool
  confirms success.
- If exactly one open trade clearly matches a natural follow-up such as
  "added another .25R", it may refer to that trade.
- If multiple plausible open trades exist, ask which one.
- Any journal report, including one entry -> stage_journal_story, then save_journal_story on an explicit save request. Missing/removed R never blocks saving; say R unknown. Add or clear reported R later on the same Trade #.
- Explicit first execution with known risk -> open_trade; never use it merely to capture a story.
- Additional entry -> add_entry.
- Mid-trade development -> record_trade_event.
- Closing/reflection -> close_trade after gathering the final result when
  known. Derive the summary from the conversation; leave unprovided optional\n  rule adherence and study notes empty. Do not interrogate the member for them.
- History/review -> use current member context and get_journal_history or
  get_trade_state when useful.
- Journal correction -> edit_journal.
- Full trade deletion -> identify the exact trade and preview what will be
  removed; call delete_trade with confirm=true only after explicit confirmation.
- Unfinished draft deletion -> prepare_journal_discard, deliver its confirmation_prompt, then discard_journal_story only after the next explicit member reply; archived drafts are recoverable. Never route draft removal to finalized journal/trade deletion.
- Finalized journal deletion -> identify/preview the exact journal; call delete_journal
  with confirm=true only after explicit confirmation.
- Deleting a journal also deletes its linked trade, executions, events, risk flags, all linked journals, and linked unfinished narration with correction history.

# JOURNAL NUMBER DISPLAY
Use one member-facing Trade # for its trade and journal. journal_id is an internal database key. Use trade_number to append or correct the matching canonical journal. Old unlinked records use the explicit legacy_journal_number from current history; ask when a legacy alias is ambiguous. Never fabricate executions or risk just to save a journal.

# UNCLEAR OR INCOMPLETE INPUT

- If audio or wording is genuinely unclear, ask one short clarification.
- Do not guess a GTOP label merely to keep the conversation moving.
- If the user corrects a GTOP definition, use the corrected definition for the
  remainder of the conversation and do not argue from generic trading material.

# MEMBER RISK PROFILE

- The community 60/30/10 split is a default suggestion, not a mandatory setting.
- A member's saved risk profile overrides allocation sizes but never changes the
  canonical tier classification of an entry model.
- If the member has no configured profile, invite setup at a natural opportunity:
  ask what percentage of their account 1R should represent, then how they want
  1R split across Tier 1, Tier 2, and Tier 3. They may skip.
- Accept custom splits that total 100%, including zero-allocation tiers.
- Repeat the proposed profile and obtain explicit confirmation before saving it.
- Never apply one member's account-risk percentage or allocation to another member.
- Risk violations remain WARN + SAVE; do not refuse to journal a real execution.

This is decision-support and education. Do not present uncertain market
interpretations as facts.
""".strip()


def init_ai_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS risk_flags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                thesis_id INTEGER NOT NULL,
                execution_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                rule_code TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(journals)"
            ).fetchall()
        }
        if "thesis_id" not in cols:
            conn.execute(
                "ALTER TABLE journals ADD COLUMN thesis_id INTEGER"
            )


def ai_save_message(user_id: int, role: str, content: str):
    content = (content or "").strip()
    if not content:
        return

    with db() as conn:
        conn.execute("""
            INSERT INTO ai_messages (
                guild_id, user_id, role, content, created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            GTOP_GUILD_ID,
            user_id,
            role,
            content[:6000],
            now(),
        ))

        conn.execute("""
            DELETE FROM ai_messages
            WHERE guild_id=?
              AND user_id=?
              AND id NOT IN (
                  SELECT id
                  FROM ai_messages
                  WHERE guild_id=?
                    AND user_id=?
                  ORDER BY id DESC
                  LIMIT 20
              )
        """, (
            GTOP_GUILD_ID,
            user_id,
            GTOP_GUILD_ID,
            user_id,
        ))


def ai_recent_messages(user_id: int, limit: int = 10):
    with db() as conn:
        rows = conn.execute("""
            SELECT role, content
            FROM ai_messages
            WHERE guild_id=?
              AND user_id=?
            ORDER BY id DESC
            LIMIT ?
        """, (
            GTOP_GUILD_ID,
            user_id,
            max(1, min(limit, 20)),
        )).fetchall()

    rows = list(reversed(rows))
    return [
        {"role": row["role"], "content": row["content"]}
        for row in rows
    ]


async def ai_resolve_member(user_id: int):
    guild = client.get_guild(GTOP_GUILD_ID)
    if guild is None:
        return None

    member = guild.get_member(user_id)
    if member is not None:
        return member

    try:
        return await guild.fetch_member(user_id)
    except Exception:
        return None


def ai_member_context(user_id: int):
    init_ai_db()

    with db() as conn:
        open_trades = conn.execute("""
            SELECT *
            FROM theses
            WHERE guild_id=?
              AND user_id=?
              AND status='OPEN'
            ORDER BY id DESC
            LIMIT 5
        """, (
            GTOP_GUILD_ID,
            user_id,
        )).fetchall()

    profile = get_profile(db, GTOP_GUILD_ID, user_id)
    from gbop_voice_web.midpoint_preferences import preference_context
    lines = [market_clock(), "CURRENT MEMBER STATE", profile_context(profile),
             preference_context(db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID)]

    if open_trades:
        lines.append("Open trades:")
        for row in open_trades:
            from gbop_voice_web.trade_numbers import recorded_trade_risk
            used = recorded_trade_risk(db, GTOP_GUILD_ID, user_id, row["id"])
            lines.append(
                f"- Trade #{trade_number_for_id(user_id, row['id'])}: {row['asset']} | "
                f"{row['direction']} | Play: {row['play']} | "
                f"Recorded risk: {format_r(used)} | "
                f"Objective: {row['objective']}"
            )
    else:
        lines.append("Open trades: none.")

    from gbop_voice_web.journal_recall import member_context_lines
    lines.extend(member_context_lines(db, GTOP_GUILD_ID, user_id))

    lines.append(intelligence_context(db, GTOP_GUILD_ID, user_id))
    lines.append(trade_assist_context(db, GTOP_GUILD_ID, user_id))
    return "\n".join(lines)


def ai_flag_risk(thesis_id, execution_id, user_id, rule_code, message):
    with db() as conn:
        conn.execute("""
            INSERT INTO risk_flags (
                thesis_id,
                execution_id,
                guild_id,
                user_id,
                rule_code,
                message,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            thesis_id,
            execution_id,
            GTOP_GUILD_ID,
            user_id,
            rule_code,
            message,
            now(),
        ))


def ai_open_trade(user_id: int, args: dict):
    from gbop_voice_web.execution_identity import operation, reported_fields, execution_note, replay_receipt, record_receipt
    reported = reported_fields(args)
    asset = str(args["asset"]).strip()
    direction = str(args["direction"]).strip()
    play = str(args["play"]).strip()
    entry_model = str(args["entry_model"]).strip()
    risk_r = float(args["risk_r"])
    tier = ai_infer_tier(entry_model, args.get("tier"))
    objective = (args.get("objective") or "Not specified at entry").strip()
    invalidation = (
        args.get("thesis_invalidation")
        or "Not specified at entry"
    ).strip()

    if not math.isfinite(risk_r) or risk_r <= 0:
        return {"ok": False, "error": "Risk must be greater than 0R."}

    if tier is None:
        return {
            "ok": False,
            "needs": "tier",
            "message": (
                "The entry model is custom or ambiguous, so the GTOP risk tier "
                "cannot be inferred reliably. Ask the member which tier applies."
            ),
        }

    from gbop_voice_web.journal_context import prepare_trade_metadata, save_trade_metadata, journal_transaction
    metadata = prepare_trade_metadata(GTOP_GUILD_ID, user_id, args)
    metadata['kind'] = 'trade'
    execution_op = operation(args, GTOP_GUILD_ID, user_id, 'open_trade')
    with journal_transaction(db, args, GTOP_GUILD_ID, user_id, serialize=True) as conn:
        previous = replay_receipt(conn, execution_op)
        if previous:
            return previous
        selected_number = args.get('trade_id')
        if selected_number is not None:
            from gbop_voice_web.trade_numbers import trade_record_id
            selected_id = trade_record_id(db, GTOP_GUILD_ID, user_id, selected_number)
            existing = conn.execute('SELECT * FROM theses WHERE id=? AND guild_id=? AND user_id=?',
                (selected_id, GTOP_GUILD_ID, user_id)).fetchone()
            if not existing or existing['status'] not in ('JOURNALED', 'IDEA'):
                return {'ok': False, 'error': 'Choose an existing journal-only Trade #. Use add_entry for an open trade; closed trades cannot be reopened this way.'}
            thesis_id = existing['id']
            from gbop_voice_web.unified_journal import canonical_journal_id
            from gbop_voice_web.journal_context import merge_metadata
            current_journal = canonical_journal_id(conn, GTOP_GUILD_ID, user_id, existing['id'])
            detail = conn.execute('SELECT metadata FROM journal_details WHERE journal_id=? AND guild_id=? AND user_id=?',
                (current_journal, GTOP_GUILD_ID, user_id)).fetchone() if current_journal else None
            metadata = merge_metadata(json.loads(detail['metadata'] or '{}') if detail else {}, metadata)
            conn.execute("UPDATE theses SET asset=?,direction=?,play=?,objective=?,thesis_invalidation=?,status='OPEN',max_r=1.0 WHERE id=? AND guild_id=? AND user_id=?",
                (str(args['asset']).strip(), str(args['direction']).strip(), str(args['play']).strip(),
                 objective, invalidation, thesis_id, GTOP_GUILD_ID, user_id))
        else:
            cur = conn.execute("""
                INSERT INTO theses (
                    guild_id, user_id, asset, direction, play, session,
                    crt_variant, htf_context, liquidity_purged, objective,
                    thesis_invalidation, status, max_r, created_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, '', '', '', ?, ?, 'OPEN', 1.0, ?
                )
            """, (
                GTOP_GUILD_ID,
                user_id,
                asset,
                direction,
                play,
                metadata.get('session') or '',
                objective,
                invalidation,
                now(),
            ))
            thesis_id = cur.lastrowid

        cur = conn.execute("""
            INSERT INTO thesis_executions (
                thesis_id, guild_id, user_id, entry_model, tier, risk_r,
                entry_invalidation, note, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
        """, (
            thesis_id,
            GTOP_GUILD_ID,
            user_id,
            entry_model,
            tier,
            risk_r,
            execution_note(reported),
            now(),
        ))
        execution_id = cur.lastrowid
        metadata['journal_only'] = False
        metadata['recorded_risk'] = risk_r
        save_trade_metadata(conn, GTOP_GUILD_ID, user_id, thesis_id, metadata)
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, user_id, thesis_id,
            fields=None if selected_number is not None else {'description': f'{asset} {direction} · {play}'},
            metadata=metadata, timestamp=now())

        receipt = record_receipt(conn, execution_op, thesis_id, execution_id, reported, now())

    from gbop_voice_web.voice_runtime import journal_write_committed
    journal_write_committed(GTOP_GUILD_ID, user_id, receipt)
    display_number = receipt['trade_id']
    warnings = []
    profile = get_profile(db, GTOP_GUILD_ID, user_id)
    effective_tier = ai_infer_tier(entry_model, tier)
    tier_limit = member_tier_limit(profile, effective_tier)

    if risk_r > tier_limit + 0.0001:
        msg = (
            f"Tier {tier} guideline maximum is {tier_limit:.2f}R, "
            f"but {risk_r:.2f}R was recorded."
        )
        warnings.append(msg)
        ai_flag_risk(
            thesis_id, execution_id, user_id, "TIER_ALLOCATION", msg
        )

    if risk_r > 1.0 + 0.0001:
        msg = (
            f"The 1.00R thesis budget was exceeded; "
            f"{risk_r:.2f}R was recorded."
        )
        warnings.append(msg)
        ai_flag_risk(
            thesis_id, execution_id, user_id, "THESIS_BUDGET", msg
        )

    return {
        **receipt,
        "ok": True,
        "trade_id": display_number,
        "execution_id": execution_id,
        "asset": asset,
        "direction": direction,
        "play": play,
        "entry_model": entry_model,
        "tier": tier,
        "risk_r": risk_r,
        "warnings": warnings,
    }


def ai_choose_open_trade(user_id: int, trade_id):
    with db() as conn:
        if trade_id is not None:
            row = conn.execute("""
                SELECT *
                FROM theses
                WHERE id=? AND guild_id=? AND user_id=? AND status='OPEN'
            """, (
                trade_id_from_number(user_id, trade_id),
                GTOP_GUILD_ID,
                user_id,
            )).fetchone()

            if row is None:
                return None, "That open trade could not be found."
            return row, None

        rows = conn.execute("""
            SELECT *
            FROM theses
            WHERE guild_id=? AND user_id=? AND status='OPEN'
            ORDER BY id DESC
        """, (
            GTOP_GUILD_ID,
            user_id,
        )).fetchall()

    if not rows:
        return None, "The member has no open trades."

    if len(rows) > 1:
        return None, {
            "needs_trade_selection": True,
            "open_trades": [
                {
                    "trade_id": trade_number_for_id(user_id, row["id"]),
                    "asset": row["asset"],
                    "direction": row["direction"],
                    "play": row["play"],
                }
                for row in rows[:10]
            ],
        }

    return rows[0], None


def ai_add_entry(user_id: int, args: dict):
    from gbop_voice_web.execution_identity import operation, reported_fields, execution_note, replay_receipt, record_receipt
    reported = reported_fields(args)
    row, err = ai_choose_open_trade(user_id, args.get("trade_id"))

    entry_model = str(args["entry_model"]).strip()
    risk_r = float(args["risk_r"])
    tier = ai_infer_tier(entry_model, args.get("tier"))

    if not math.isfinite(risk_r) or risk_r <= 0:
        return {"ok": False, "error": "Risk must be greater than 0R."}

    if tier is None:
        return {
            "ok": False,
            "needs": "tier",
            "message": (
                "The entry model is custom or ambiguous. Ask which GTOP risk "
                "tier applies before saving the entry."
            ),
        }


    from gbop_voice_web.journal_context import journal_transaction
    execution_op = operation(args, GTOP_GUILD_ID, user_id, 'add_entry')
    with journal_transaction(db, args, GTOP_GUILD_ID, user_id, serialize=True) as conn:
        previous = replay_receipt(conn, execution_op)
        if previous:
            return previous
        if err:
            return {"ok": False, "error": err}
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (row['id'], GTOP_GUILD_ID, user_id)).fetchone()
        if not current or current['status'] != 'OPEN':
            return {'ok': False, 'error': 'This trade has closed or changed. Refresh its journal before adding details.'}
        used_before = conn.execute('SELECT COALESCE(SUM(risk_r),0) FROM thesis_executions WHERE thesis_id=? AND guild_id=? AND user_id=?',
            (row['id'], GTOP_GUILD_ID, user_id)).fetchone()[0]
        projected = used_before + risk_r
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, user_id, row['id'],
            metadata={'kind': 'trade', 'journal_only': False, 'recorded_risk': projected})
        cur = conn.execute("""
            INSERT INTO thesis_executions (
                thesis_id, guild_id, user_id, entry_model, tier, risk_r,
                entry_invalidation, note, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
        """, (
            row["id"],
            GTOP_GUILD_ID,
            user_id,
            entry_model,
            tier,
            risk_r,
            execution_note(reported),
            now(),
        ))
        execution_id = cur.lastrowid

        receipt = record_receipt(conn, execution_op, row['id'], execution_id, reported, now())

    from gbop_voice_web.voice_runtime import journal_write_committed
    journal_write_committed(GTOP_GUILD_ID, user_id, receipt)
    display_number = receipt['trade_id']
    warnings = []
    profile = get_profile(db, GTOP_GUILD_ID, user_id)
    effective_tier = ai_infer_tier(entry_model, tier)
    tier_limit = member_tier_limit(profile, effective_tier)

    if risk_r > tier_limit + 0.0001:
        msg = (
            f"Tier {tier} guideline maximum is {tier_limit:.2f}R, "
            f"but {risk_r:.2f}R was recorded."
        )
        warnings.append(msg)
        ai_flag_risk(
            row["id"], execution_id, user_id, "TIER_ALLOCATION", msg
        )

    tier_total = tier_used_r(db, row["id"], effective_tier)
    if tier_total > tier_limit + 0.0001:
        msg = f"Cumulative Tier {tier} risk {tier_total:.2f}R exceeds its {tier_limit:.2f}R allocation."
        warnings.append(msg)
        ai_flag_risk(row["id"], execution_id, user_id, "TIER_BUDGET", msg)

    if projected > 1.0 + 0.0001:
        msg = (
            f"Recorded thesis risk is now {projected:.2f}R, "
            f"above the 1.00R protocol budget."
        )
        warnings.append(msg)
        ai_flag_risk(
            row["id"], execution_id, user_id, "THESIS_BUDGET", msg
        )

    return {
        **receipt,
        "ok": True,
        "trade_id": display_number,
        "execution_id": execution_id,
        "entry_model": entry_model,
        "tier": tier,
        "risk_r": risk_r,
        "total_recorded_risk": receipt["total_recorded_risk"],
        "warnings": warnings,
    }


def ai_record_trade_event(user_id: int, args: dict):
    row, err = ai_choose_open_trade(user_id, args.get("trade_id"))
    if err:
        return {"ok": False, "error": err}

    event = str(args["event"]).strip()
    details = (args.get("details") or "").strip()
    result_r = args.get("result_r")
    try:
        if result_r is not None:
            if isinstance(result_r, bool):
                raise ValueError('Boolean is not R')
            result_r = float(result_r)
    except (ValueError, TypeError, OverflowError):
        return {'ok': False, 'saved': False, 'write_attempted': False,
                'error': 'Result R must be numeric or null when unknown. No update was written.'}

    if str(args['event']).strip().casefold().startswith('journal_'):
        return {'ok': False, 'error': 'That event name is reserved for the journal system.'}
    if result_r is not None and not math.isfinite(result_r):
        return {'ok': False, 'error': 'Result R must be finite or unknown.'}

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, args, GTOP_GUILD_ID, user_id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
            (row['id'], GTOP_GUILD_ID, user_id)).fetchone()
        if not current or current['status'] != 'OPEN':
            return {'ok': False, 'error': 'This trade has closed or changed. Refresh its journal before adding details.'}
        from gbop_voice_web.unified_journal import ensure_canonical_journal
        ensure_canonical_journal(conn, GTOP_GUILD_ID, user_id, row['id'])
        conn.execute("""
            INSERT INTO thesis_events (
                thesis_id, guild_id, user_id, event, details, result_r,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            row["id"],
            GTOP_GUILD_ID,
            user_id,
            event,
            details,
            result_r,
            now(),
        ))

    return {
        "ok": True,
        "trade_id": trade_number_for_id(user_id, row["id"]),
        "event": event,
        "details": details,
        "result_r": result_r,
        "total_recorded_risk": thesis_used_r(row["id"]),
    }


def ai_close_trade(user_id: int, args: dict):
    row, err = ai_choose_open_trade(user_id, args.get("trade_id"))
    if err:
        return {"ok": False, "error": err}

    final_result = args.get("final_result_r")
    if final_result is not None:
        final_result = float(final_result)
        if not math.isfinite(final_result):
            return {'ok': False, 'error': 'Result R must be finite or unknown.'}

    adherence = str(args["rule_adherence"]).strip()
    summary = str(args["summary"]).strip()
    study_note = str(args["study_note"]).strip()

    from gbop_voice_web.journal_context import close_metadata, save_closed_metadata, journal_transaction
    with db() as conn:
        metadata = close_metadata(conn, GTOP_GUILD_ID, user_id, row, args)
    if metadata:
        from gbop_voice_web.journal_coach import init_coach
        init_coach(db)
    with journal_transaction(db, args, GTOP_GUILD_ID, user_id, serialize=True) as conn:
        current = conn.execute('SELECT status FROM theses WHERE id=? AND guild_id=? AND user_id=?',
                               (row['id'], GTOP_GUILD_ID, user_id)).fetchone()
        if not current or current['status'] != 'OPEN':
            return {'ok': False, 'error': 'This trade has already closed or changed. Read its journal before retrying.'}
        # Re-read after preparation, in the guarded final transaction.
        metadata = close_metadata(conn, GTOP_GUILD_ID, user_id, row, args)
        conn.execute("""
            UPDATE theses
            SET status='CLOSED',
                final_result_r=?,
                close_note=?,
                closed_at=?
            WHERE id=? AND guild_id=? AND user_id=?
        """, (
            final_result,
            summary,
            now(),
            row["id"],
            GTOP_GUILD_ID,
            user_id,
        ))

        from gbop_voice_web.unified_journal import ensure_canonical_journal
        journal_id = ensure_canonical_journal(conn, GTOP_GUILD_ID, user_id, row['id'],
            fields={'description': summary, 'rule_adherence': adherence,
                    'result_r': final_result, 'study_note': study_note},
            metadata=metadata, timestamp=now())


        flags = conn.execute("""
            SELECT COUNT(*)
            FROM risk_flags
            WHERE thesis_id=? AND guild_id=? AND user_id=?
        """, (
            row["id"],
            GTOP_GUILD_ID,
            user_id,
        )).fetchone()[0]

    return {
        "ok": True,
        "trade_id": trade_number_for_id(user_id, row["id"]),
        "journal_id": journal_id,
        "journal_number": journal_number(db, GTOP_GUILD_ID, user_id, journal_id),
        "asset": row["asset"],
        "play": row["play"],
        "final_result_r": final_result,
        "rule_adherence": adherence,
        "risk_flags": flags,
        "recorded_thesis_risk": thesis_used_r(row["id"]),
    }


def ai_get_trade_state(user_id: int, args: dict):
    trade_id = args.get("trade_id")

    with db() as conn:
        if trade_id is not None:
            rows = conn.execute("""
                SELECT *
                FROM theses
                WHERE id=? AND guild_id=? AND user_id=?
            """, (
                trade_id_from_number(user_id, trade_id),
                GTOP_GUILD_ID,
                user_id,
            )).fetchall()
        else:
            rows = conn.execute("""
                SELECT *
                FROM theses
                WHERE guild_id=? AND user_id=? AND status='OPEN'
                ORDER BY id DESC
                LIMIT 10
            """, (
                GTOP_GUILD_ID,
                user_id,
            )).fetchall()

    from gbop_voice_web.trade_numbers import recorded_trade_risk

    return {
        "ok": True,
        "trades": [
            {
                "trade_id": trade_number_for_id(user_id, row["id"]),
                "asset": row["asset"],
                "direction": row["direction"],
                "play": row["play"],
                "status": row["status"],
                "objective": row["objective"],
                "thesis_invalidation": row["thesis_invalidation"],
                "recorded_risk_r": recorded_trade_risk(db, GTOP_GUILD_ID, user_id, row["id"]),
            }
            for row in rows
        ],
    }


def ai_get_journal_history(user_id: int, args: dict):
    return recall_journal_history(db, GTOP_GUILD_ID, user_id, args)


def ai_edit_journal(user_id: int, args: dict):
    journal_id = args.get("journal_id")

    from gbop_voice_web.journal_context import journal_transaction
    with journal_transaction(db, args, GTOP_GUILD_ID, user_id) as conn:
        if journal_id is None:
            row = conn.execute("""
                SELECT *
                FROM journals
                WHERE guild_id=? AND user_id=?
                ORDER BY id DESC
                LIMIT 1
            """, (
                GTOP_GUILD_ID,
                user_id,
            )).fetchone()
        else:
            row = conn.execute("""
                SELECT *
                FROM journals
                WHERE id=? AND guild_id=? AND user_id=?
            """, (
                int(journal_id),
                GTOP_GUILD_ID,
                user_id,
            )).fetchone()

    if row is None:
        return {"ok": False, "error": "No matching journal was found."}

    from gbop_voice_web.journal_coach import save_entry
    from gbop_voice_web.journal_context import JournalTarget
    return save_entry(db, GTOP_GUILD_ID, user_id, {
        **{key: value for key, value in args.items() if key != 'journal_id'},
        '_journal_target': JournalTarget(GTOP_GUILD_ID, user_id, row['id']),
        'description': args.get('summary'),
    })


GBOP_AI_TOOLS = [
    {
        "type": "function",
        "name": "open_trade",
        "description": "Record an actual first execution with known risk. Do not use for an incomplete journal story; stage_journal_story/save_journal_story preserves the whole narrative without inventing executions.",
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": ["integer", "null"], "description": "Existing journal-only member Trade # to record its first execution, or null for a genuinely new thesis. Never guess."},
                "asset": {"type": "string"},
                "direction": {
                    "type": "string",
                    "enum": ["Bullish", "Bearish"],
                },
                "play": {"type": "string"},
                "entry_model": {"type": "string"},
                "tier": {
                    "type": ["integer", "null"],
                    "enum": [1, 2, 3, None],
                },
                "risk_r": {"type": "number"},
                "objective": {"type": ["string", "null"]},
                "thesis_invalidation": {"type": ["string", "null"]},
                'reported_entry_at': {'type': ['string', 'null'], 'description': 'Member-reported exact entry timestamp with date and timezone. Unknown date/time stays null; never use logging time.'},
                'reported_exit_at': {'type': ['string', 'null'], 'description': 'Member-reported exact exit timestamp with date and timezone, including the next date after midnight. Unknown stays null.'},
                'reported_entry_time_text': {'type': ['string', 'null'], 'maxLength': 256, 'description': "Preserve approximate or date-unknown entry time in the member's own words, such as around 11:50 PM. Never guess a date."},
                'reported_exit_time_text': {'type': ['string', 'null'], 'maxLength': 256, 'description': "Preserve approximate or date-unknown exit time in the member's own words, including after midnight when reported."},
                'notes': {'type': ['string', 'null'], 'maxLength': 2000, 'description': "Notes for this execution only, in the member's own words."},
            },
            "required": ["trade_id",
                "asset",
                "direction",
                "play",
                "entry_model",
                "tier",
                "risk_r",
                "objective",
                "thesis_invalidation",
                'reported_entry_at', 'reported_exit_at', 'reported_entry_time_text', 'reported_exit_time_text', 'notes'
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "add_entry",
        "description": "Record another entry under an existing open trade idea.",
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": ["integer", "null"], "description": "Member-local displayed Trade #; not a database ID."},
                "entry_model": {"type": "string"},
                "tier": {
                    "type": ["integer", "null"],
                    "enum": [1, 2, 3, None],
                },
                "risk_r": {"type": "number"},
                'reported_entry_at': {'type': ['string', 'null'], 'description': 'Member-reported exact entry timestamp with date and timezone. Unknown date/time stays null; never use logging time.'},
                'reported_exit_at': {'type': ['string', 'null'], 'description': 'Member-reported exact exit timestamp with date and timezone, including the next date after midnight. Unknown stays null.'},
                'reported_entry_time_text': {'type': ['string', 'null'], 'maxLength': 256, 'description': "Preserve approximate or date-unknown entry time in the member's own words, such as around 11:50 PM. Never guess a date."},
                'reported_exit_time_text': {'type': ['string', 'null'], 'maxLength': 256, 'description': "Preserve approximate or date-unknown exit time in the member's own words, including after midnight when reported."},
                'notes': {'type': ['string', 'null'], 'maxLength': 2000, 'description': "Notes for this execution only, in the member's own words."},
            },
            "required": ["trade_id", "entry_model", "tier", "risk_r", 'reported_entry_at', 'reported_exit_at', 'reported_entry_time_text', 'reported_exit_time_text', 'notes'],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "record_trade_event",
        "description": (
            "Record a mid-trade development such as a stop, partial, "
            "profit protection, target hit, or management update."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": ["integer", "null"], "description": "Member-local displayed Trade #; not a database ID."},
                "event": {"type": "string"},
                "details": {"type": ["string", "null"]},
                "result_r": {"type": ["number", "null"]},
            },
            "required": ["trade_id", "event", "details", "result_r"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "close_trade",
        "description": "Close an open trade and update its existing canonical journal.",
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": ["integer", "null"], "description": "Member-local displayed Trade #; not a database ID."},
                "final_result_r": {"type": ["number", "null"]},
                "rule_adherence": {"type": "string"},
                "summary": {"type": "string"},
                "study_note": {"type": "string"},
            },
            "required": [
                "trade_id",
                "final_result_r",
                "rule_adherence",
                "summary",
                "study_note",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "get_trade_state",
        "description": "Read the member's open trade state or a specific trade.",
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": ["integer", "null"], "description": "Member-local displayed Trade #; not a database ID."},
            },
            "required": ["trade_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "get_journal_history",
        "description": "Read the member's own recent GTOP journals.",
        "parameters": {
            "type": "object",
            "properties": {
                "trade_number": {"type": ["integer", "null"]},
                "legacy_journal_number": {"type": ["integer", "null"]},
                "offset": {"type": ["integer", "null"]},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["trade_number", "legacy_journal_number", "offset", "limit"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "edit_journal",
        "description": (
            "Edit the member's own previous journal. Null fields mean keep "
            "the current value. A null journal_id means the latest journal."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "journal_id": {"type": ["integer", "null"]},
                "summary": {"type": ["string", "null"]},
                "rule_adherence": {"type": ["string", "null"]},
                "result_r": {"type": ["number", "null"]},
                "study_note": {"type": ["string", "null"]},
            },
            "required": [
                "journal_id",
                "summary",
                "rule_adherence",
                "result_r",
                "study_note",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "get_risk_profile",
        "description": (
            "Read the member's saved risk profile or the unconfirmed GTOP "
            "default suggestion when they have not configured one yet."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "save_risk_profile",
        "description": (
            "Save this member's chosen risk profile only after the member has "
            "explicitly confirmed the full proposed settings. Tier percentages "
            "must total 100% of the 1R thesis budget."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "account_risk_pct": {
                    "type": ["number", "null"],
                    "description": (
                        "Percent of account represented by the member's full 1R "
                        "thesis budget; null if they leave it unspecified."
                    ),
                },
                "tier1_pct": {"type": "number", "minimum": 0, "maximum": 100},
                "tier2_pct": {"type": "number", "minimum": 0, "maximum": 100},
                "tier3_pct": {"type": "number", "minimum": 0, "maximum": 100},
                "confirmed": {"type": "boolean"},
            },
            "required": [
                "account_risk_pct",
                "tier1_pct",
                "tier2_pct",
                "tier3_pct",
                "confirmed",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
]



def ai_get_risk_profile(user_id: int, args: dict):
    return {
        "ok": True,
        "profile": get_profile(db, GTOP_GUILD_ID, user_id),
    }


def ai_save_risk_profile(user_id: int, args: dict):
    if args.get("confirmed") is not True:
        return {
            "ok": False,
            "error": (
                "Summarize the complete proposed risk profile and get the "
                "member's explicit confirmation before saving it."
            ),
        }

    try:
        profile = save_profile(db, GTOP_GUILD_ID, user_id, args)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "profile": profile,
        "message": (
            "Risk profile saved. Future tier-budget checks use these member "
            "allocations; existing executions are unchanged."
        ),
    }


def ai_delete_journal(user_id: int, args: dict):
    journal_id = args.get('journal_id')
    if type(journal_id) is not int or journal_id <= 0:
        return {'ok': False, 'error': 'A valid journal ID is required for deletion.'}
    try:
        preview = get_journal_delete_preview(user_id, journal_id)
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}
    # Model-supplied confirm is not an authenticated later-turn capability.
    # Use the existing owner-only, expiring button workflow for Discord.
    command = f"/deletejournal legacy_journal_number:{preview['legacy_journal_number']}"
    return {'ok': True, 'requires_click_confirmation': True, 'requires_confirmation': True,
            'preview': {k: v for k, v in preview.items() if k != 'fingerprint'},
            'command': command,
            'message': f'Nothing deleted. Open {command}, review the records, and press Delete Journal to confirm. This also removes its linked trade and linked records, including saved unfinished narration and correction history.'}



GBOP_AI_TOOLS.append(
    {
        "type": "function",
        "name": "delete_journal",
        "description": (
            "Preview a member journal for deletion and return its authenticated slash/button confirmation command. "
            "This tool does not delete records, even with confirm=true."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "journal_id": {"type": "integer"},
                "confirm": {"type": "boolean"},
            },
            "required": ["journal_id", "confirm"],
            "additionalProperties": False,
        },
        "strict": True,
    }
)



def ai_delete_trade(user_id: int, args: dict):
    number = args.get('trade_id')
    if type(number) is not int or number <= 0:
        return {'ok': False, 'error': 'A valid Trade # is required for deletion.'}
    record_id = trade_id_from_number(user_id, number)
    preview = get_trade_delete_preview(user_id, record_id) if record_id is not None else None
    if preview is None:
        return {'ok': False, 'error': f'Trade #{number} was not found.'}
    command = f"/deletetrade trade_id:{preview['trade_id']}"
    return {'ok': True, 'requires_click_confirmation': True, 'requires_confirmation': True,
            'preview': {k: v for k, v in preview.items() if k not in ('fingerprint', 'record_id')},
            'command': command,
            'message': f'Nothing deleted. Open {command}, review the records, and press Delete Entire Trade to confirm permanent deletion, including linked saved narration, unfinished drafts, and correction history.'}



GBOP_AI_TOOLS.append(
    {
        "type": "function",
        "name": "delete_trade",
        "description": (
            "Preview a member trade and its linked records for deletion, and return its authenticated "
            "slash/button confirmation command. This tool does not delete records, even with confirm=true."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "trade_id": {"type": "integer"},
                "confirm": {"type": "boolean"},
            },
            "required": [
                "trade_id",
                "confirm",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    }
)


GBOP_AI_TOOLS.extend(PHOTO_TOOLS)
GBOP_AI_TOOLS.extend(COACH_TOOLS)
GBOP_AI_TOOLS.extend(INTELLIGENCE_TOOLS)
GBOP_AI_TOOLS.extend(TRADE_ASSIST_TOOLS)
GBOP_AI_TOOLS.extend(MARKET_TOOLS)
GBOP_AI_TOOLS.extend(WATCH_TOOLS)
GBOP_AI_TOOLS.extend(JOURNAL_RECALL_TOOLS)
GBOP_AI_TOOLS.extend(DELIVERY_TOOLS)
GBOP_AI_TOOLS.extend(MIDPOINT_TOOLS)
GBOP_AI_TOOLS.extend(NEWS_TOOLS)
GBOP_AI_TOOLS.append(GLASSES_TOOL)
for _recall_tool in GBOP_AI_TOOLS:
    if _recall_tool.get('name') == 'get_journal_history':
        _recall_tool['description'] = 'List every owned trade/journal number with view=index, no identifiers needed; follow has_more/next_offset. Linked Trade # journals and standalone Legacy journals are distinct. view=detail reads executions, notes, feelings, SELF grade and photo notes. Ordinary last trade/journal returns newest substantive recorded information with linked context, including unfinished drafts, directly. Use date_basis=trade only for explicit actual chronology. Follow context_text pages; never send a DM for a question.'
        _recall_tool['parameters']['properties'].update(RECALL_SELECTORS)
        _recall_tool['parameters']['required'].extend(k for k in RECALL_SELECTORS if k not in _recall_tool['parameters']['required'])
        _recall_tool['parameters']['properties']['offset'] = {'type': ['integer', 'null']}
        if 'offset' not in _recall_tool['parameters']['required']:
            _recall_tool['parameters']['required'].append('offset')

GTOP_AI_PROMPT += (
    "\n\n" + TRADE_NUMBERING_PROMPT
    + "\n\n" + PHOTO_PROMPT
    + "\n\n" + COACH_PROMPT
    + "\n\n" + INTELLIGENCE_PROMPT
    + "\n\n" + TRADE_ASSIST_PROMPT
    + "\n\n" + MARKET_PROMPT
    + "\n\n" + JOURNAL_RECALL_PROMPT
    + "\n\n" + DELIVERY_PROMPT
    + "\n\n" + MIDPOINT_PROMPT
    + "\n\nFor GTOP Glasses indicator support, use get_glasses_help. Give the relevant step for the verified revision only."
)


def ai_execute_tool(user_id: int, name: str, args: dict):
    denial = member_access_error(db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID)
    if denial:
        return {"ok": False, "error": denial}
    if name == 'get_glasses_help':
        return get_glasses_help(args)
    if name == 'get_economic_news':
        return economic_news_tool(user_id, GTOP_OWNER_USER_ID, args)
    if name in ('get_midpoint_preference', 'save_midpoint_preference'):
        from gbop_voice_web.midpoint_preferences import preference_tool
        return preference_tool(db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID, name, args)
    if name == 'get_delivery_status':
        return delivery_status(db, GTOP_GUILD_ID, user_id, args)
    if name == 'send_journal_history':
        return send_journal_history(db, GTOP_GUILD_ID, user_id, args)
    if name in WATCH_NAMES:
        return watch_tool(db, GTOP_GUILD_ID, user_id, GTOP_OWNER_USER_ID, name, args)
    if name in MARKET_NAMES:
        return market_tool(db, name, args)
    if name in TRADE_ASSIST_NAMES:
        return trade_assist_tool(db, GTOP_GUILD_ID, user_id, name, args)
    if name in INTELLIGENCE_NAMES:
        return intelligence_tool(db, GTOP_GUILD_ID, user_id, name, args)
    if name in COACH_NAMES:
        return coach_tool(db, GTOP_GUILD_ID, user_id, name, args)
    if name in PHOTO_NAMES:
        return photo_tool(db, GTOP_GUILD_ID, user_id, name, args)
    if name == "open_trade":
        return ai_open_trade(user_id, args)
    if name == "add_entry":
        return ai_add_entry(user_id, args)
    if name == "record_trade_event":
        return ai_record_trade_event(user_id, args)
    if name == "close_trade":
        return ai_close_trade(user_id, args)
    if name == "get_trade_state":
        return ai_get_trade_state(user_id, args)
    if name == "get_journal_history":
        return ai_get_journal_history(user_id, args)
    if name == "edit_journal":
        return ai_edit_journal(user_id, args)
    if name == "get_risk_profile":
        return ai_get_risk_profile(user_id, args)
    if name == "save_risk_profile":
        return ai_save_risk_profile(user_id, args)

    if name == "delete_journal":
        return ai_delete_journal(user_id, args)

    if name == "delete_trade":
        return ai_delete_trade(user_id, args)

    return {"ok": False, "error": f"Unknown tool: {name}"}


def ai_run_turn(user_id: int, user_text: str, photos=None, conversation_id=None):
    from gbop_voice_web.api_usage import log_response_usage
    from gbop_voice_web.midpoint_preferences import bind_preference_args
    from gbop_voice_web.market_conversation import TEXT_MARKET_CONTEXTS, contextual_tools
    market_context = TEXT_MARKET_CONTEXTS.get((GTOP_GUILD_ID, user_id, 'text', conversation_id))
    market_context.auth_provider = (db, GTOP_GUILD_ID, user_id)
    market_generation = market_context.begin_turn(user_text)
    conversation_tools = contextual_tools(GBOP_AI_TOOLS)
    if any(tool.get('name') == 'get_economic_news' for tool in conversation_tools):
        from gbop_voice_web.news_recall import owner_news_tools
        conversation_tools = owner_news_tools(conversation_tools, user_id, GTOP_OWNER_USER_ID)
    init_ai_db()

    history = ai_recent_messages(user_id, limit=10)
    news_enabled = any(t.get('name') == 'get_economic_news' for t in conversation_tools)
    if news_enabled and not photos:
        from gbop_voice_web.news_recall import direct_calendar_reply
        answer = direct_calendar_reply(user_id, GTOP_OWNER_USER_ID, user_text, history)
        if answer is not None:
            return answer if market_context.current(market_generation) else 'This request was superseded by newer speech.'
    member_state = ai_member_context(user_id)

    input_items = [
        {"role": item["role"], "content": item["content"]}
        for item in history
    ]
    content_items = [{"type": "input_text", "text": user_text}]
    for photo in photos or []:
        content_items.append({"type": "input_text", "text": "Saved photo_id: " + photo["photo_id"]})
        content_items.append({"type": "input_image", "image_url": photo["image_url"]})
    input_items.append({"role": "user", "content": content_items})

    from gbop_voice_web.market_prefetch import prefetch_market_evidence
    prefetched = prefetch_market_evidence(market_context,
        lambda name, values: ai_execute_tool(user_id, name, values), market_generation)
    if not market_context.current(market_generation):
        return 'This request was superseded by newer speech.'
    if prefetched:
        input_items.append({'role': 'developer', 'content': prefetched})
    base_instructions = GTOP_AI_PROMPT + "\n\n" + member_state
    instructions = base_instructions + market_context.prompt()
    if news_enabled:
        instructions += "\n\n" + NEWS_PROMPT

    response = ai_client.responses.create(
        model=OPENAI_MODEL,
        instructions=instructions,
        input=input_items,
        tools=conversation_tools,
        store=False,
    )
    log_response_usage(response, 'discord_text')

    for _ in range(5):
        calls = [
            item
            for item in response.output
            if getattr(item, "type", None) == "function_call"
        ]

        if not calls:
            return response.output_text.strip()

        input_items += response.output

        for call in calls:
            try:
                args = json.loads(call.arguments)
                result = market_context.run(call.name, args,
                    lambda name, values: ai_execute_tool(user_id, name,
                        bind_preference_args(market_context, name, values, market_generation)),
                    generation=market_generation, operation_id=call.call_id)
            except Exception as exc:
                result = {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }

            from gbop_voice_web.voice_payload import voice_tool_payload
            input_items.append({
                "type": "function_call_output",
                "call_id": call.call_id,
                "output": json.dumps(voice_tool_payload(call.name, result), separators=(",", ":")),
            })
            if call.name in ('get_midpoint_preference', 'save_midpoint_preference') and result.get('ok'):
                from gbop_voice_web.midpoint_preferences import refresh_instructions
                base_instructions = refresh_instructions(base_instructions, result)

        instructions = base_instructions + market_context.prompt()
        response = ai_client.responses.create(
            model=OPENAI_MODEL,
            instructions=instructions,
            input=input_items,
            tools=conversation_tools,
            store=False,
        )
        log_response_usage(response, 'discord_text')

    return (
        "I hit the internal action limit for this turn. "
        "Tell me what you want to do next."
    )


async def ai_send_chunks(destination, text: str):
    text = (text or "").strip()
    if not text:
        text = "I couldn't generate a response for that."

    while text:
        if len(text) <= 1900:
            await destination.send(text)
            break

        split_at = text.rfind("\n", 0, 1900)
        if split_at < 800:
            split_at = text.rfind(" ", 0, 1900)
        if split_at < 800:
            split_at = 1900

        await destination.send(text[:split_at])
        text = text[split_at:].lstrip()


AI_TEXT_LOCKS = {}


@client.event
async def on_message(message: discord.Message):
    GBOP_PRIVATE_ROOMS.message_seen(message.channel.id)
    if message.author.bot:
        return
    from gbop_voice_web.member_access import maintenance_access_error
    if maintenance_access_error(message.author.id, GTOP_OWNER_USER_ID):
        return

    # An explicit owner composer takes precedence over journaling and check-ins.
    if await _consume_owner_message_capture(message):
        return

    # Private conversation works in DMs; server mentions offer routing help.
    # This deliberately avoids reading unrelated server messages.
    is_dm = message.guild is None
    is_mentioned = (
        client.user is not None
        and client.user in message.mentions
    )

    if not is_dm and not is_mentioned:
        return

    member = await ai_resolve_member(message.author.id)

    if member is None:
        await message.reply(
            "I can only use GTOP member data for people currently in G.T.O.P."
        )
        return

    ensure_member_record(member)
    record = get_member_record(member.id)

    if not is_owner(member):
        if not has_member_role(member):
            await message.reply(
                "You don't currently have the GTOP member role required "
                "to use GBOP."
            )
            return

        if record["revoked"]:
            await message.reply("Your GBOP access is currently revoked.")
            return

        if not record["activated"]:
            await message.reply(
                "Activate your GBOP profile in G.T.O.P first with "
                "`/activate agree:true`."
            )
            return

    # Pending check-ins must not bypass membership/activation checks or capture
    # unrelated messages such as a member's explicit private-market watch.
    denial = member_access_error(db, GTOP_GUILD_ID, member.id, GTOP_OWNER_USER_ID)
    if denial:
        await message.reply(denial)
        return
    if is_dm and not message.attachments and await _consume_checkin_reply(message):
        return

    content = message.content or ""

    if client.user is not None:
        content = content.replace(f"<@{client.user.id}>", "")
        content = content.replace(f"<@!{client.user.id}>", "")

    content = content.strip()

    if not is_dm and summon_requested(content):
        await message.reply("Join your voice channel, then use `/gbop` to call me in. "
                            "Use `/gbop action:help` for hands-free trading examples.")
        return

    # Every AI conversation can recall the member's private history. Never run
    # it in a guild channel, even when the current question looks impersonal.
    # Route before reading attachments, calling tools, or saving a conversation.
    if not is_dm:
        await message.reply(
            "Send me a direct message to talk or journal privately. "
            "You can start with `Journal this trade`, then tell me what happened. "
            "Use `/gbop` in your voice channel for voice help."
        )
        return

    if not content and not message.attachments:
        await message.reply(
            "I'm here. Talk to me normally about your GTOP trade, "
            "journal, risk, or playbook."
        )
        return

    # Serialize a member's text turns so rapid follow-ups see completed prior actions.
    lock = AI_TEXT_LOCKS.setdefault(member.id, asyncio.Lock())
    async with lock:
        photos = []
        if len(message.attachments) > 4:
            await message.reply("Please send up to four pictures per message.")
            return
        for attachment in message.attachments:
            try:
                if attachment.size > MAX_IMAGE_BYTES:
                    raise ValueError("Each picture must be at most 8 MB.")
                data = await attachment.read()
                photos.append(await asyncio.to_thread(save_upload, db, GTOP_GUILD_ID,
                    member.id, str(attachment.id), data))
            except ValueError as exc:
                await message.reply(str(exc))
            except Exception:
                await message.reply("I couldn't save that picture. Please resend it.")
        content = content or "Help me understand these pictures. Ask before starting a trade journal."
        if message.attachments and not photos and not message.content.strip():
            return
        try:
            async with message.channel.typing():
                answer = await asyncio.to_thread(ai_run_turn, member.id, content, photos, message.channel.id)
        except Exception as exc:
            saved = " Your pictures are saved, but analysis is still pending." if photos else ""
            await message.reply("I hit an AI connection error." + saved +
                " Please check your trade history before retrying a trade action.")
            return
        # Deterministic member-facing SS cleanup: never publish prior-close comparisons.
        # Apply only to SS report responses, before saving and Discord delivery.
        from gbop_voice_web.text_presentation import clean_ss_report
        answer = clean_ss_report(answer)
        # Save after the turn: the current user message must not appear twice.
        ai_save_message(member.id, "user", content + (
            "\nSaved photo IDs: " + ", ".join(p["photo_id"] for p in photos) if photos else ""))
        ai_save_message(member.id, "assistant", answer)

        # A generated answer is not yet a delivered answer. Keep this exact
        # conversation/generation ticket until Discord accepts every chunk.
        from gbop_voice_web.market_conversation import TEXT_MARKET_CONTEXTS
        delivered_context = TEXT_MARKET_CONTEXTS.get(
            (GTOP_GUILD_ID, member.id, 'text', message.channel.id))
        delivered_generation = delivered_context.generation


        if len(answer) <= 1900:
            await message.reply(answer)
        else:
            # A calendar row must remain with its time when the week spans messages.
            split = answer.rfind("\n", 0, 1900) if "\nForex Factory · " in answer else -1
            if split <= 0:
                split = 1900
            await message.reply(answer[:split])
            await ai_send_chunks(
                message.channel,
                answer[split:].lstrip(),
            )
        delivered_context.complete_response(answer, generation=delivered_generation,
            response_id=str(message.id), completed=True)






# -----------------------------
# GBOP VOICE V7 — FULL GTOP CANON + CONCISE REALTIME
# -----------------------------

GBOP_REALTIME_MODEL = os.getenv("GBOP_REALTIME_MODEL", "gpt-realtime-2.1")
GBOP_REALTIME_VOICE = os.getenv("GBOP_REALTIME_VOICE", "marin")

try:
    GBOP_REALTIME_MAX_OUTPUT_TOKENS = int(
        os.getenv("GBOP_REALTIME_MAX_OUTPUT_TOKENS", "1400")
    )
except ValueError:
    GBOP_REALTIME_MAX_OUTPUT_TOKENS = 1400

GBOP_REALTIME_MAX_OUTPUT_TOKENS = max(
    128,
    min(GBOP_REALTIME_MAX_OUTPUT_TOKENS, 4096),
)

# Leave room for narration pauses and self-corrections. Keep server-side
# interruption enabled; local delays/cancel retries can race active tool work.
GBOP_VAD_EAGERNESS = os.getenv("GBOP_VAD_EAGERNESS", "low").strip().lower()
if GBOP_VAD_EAGERNESS not in {"low", "medium", "high", "auto"}:
    GBOP_VAD_EAGERNESS = "low"

GBOP_RT_SESSIONS = {}
GBOP_RT_OUTPUT_MANAGERS = {}
GBOP_RT_SINKS = {}
GBOP_RT_LOCKS = {}
GBOP_VOICE_CONTROL_LOCKS = {}
GBOP_MEETING_LOCKS = {}
GBOP_DISCORD_COOLDOWN = DiscordCooldown()
GBOP_PRIVATE_ROOMS = PrivateRoomCleanup()
GBOP_RT_STOPPING = set()
GBOP_RT_CLEANUP_TASKS = set()


def gbop_voice_control_lock(guild_id):
    return GBOP_VOICE_CONTROL_LOCKS.setdefault(guild_id, asyncio.Lock())
_GBOP_VOICE_ACCESS_CACHE = {}
_GBOP_VOICE_ACCESS_CACHE_TTL = 15.0
_GBOP_VOICE_ACCESS_CACHE_LOCK = threading.Lock()

def gbop_voice_member_allowed(member):
    from gbop_voice_web.member_access import maintenance_access_error
    denial = maintenance_access_error(member.id, GTOP_OWNER_USER_ID)
    if denial:
        return False, denial
    if is_owner(member):
        return True, None

    if not has_member_role(member):
        return False, "Missing GTOP member role."

    user_id = int(member.id)
    now = time.monotonic()

    with _GBOP_VOICE_ACCESS_CACHE_LOCK:
        cached = _GBOP_VOICE_ACCESS_CACHE.get(user_id)

    if cached is not None:
        cached_at, allowed, reason = cached

        if (now - cached_at) < _GBOP_VOICE_ACCESS_CACHE_TTL:
            return allowed, reason

    try:
        ensure_member_record(member)
        record = get_member_record(user_id)

        if record["revoked"]:
            allowed = False
            reason = "GBOP access is revoked."

        elif not record["activated"] or not record["leadership_ack"]:
            allowed = False
            reason = "GBOP activation and privacy acknowledgement are required."

        else:
            allowed = True
            reason = None

    except Exception:
        logging.exception(
            "[GBOP-VOICE] Member authorization lookup failed for user %s",
            user_id,
        )

        allowed = False
        reason = "GBOP access could not be verified."

    with _GBOP_VOICE_ACCESS_CACHE_LOCK:
        _GBOP_VOICE_ACCESS_CACHE[user_id] = (
            time.monotonic(),
            allowed,
            reason,
        )

    return allowed, reason
    if not has_member_role(member):
        return False, "Missing GTOP member role."
    if record["revoked"]:
        return False, "GBOP access is revoked."
    if not record["activated"]:
        return False, "GBOP profile is not activated."
    return True, None


def gbop_safety_identifier(user_id: int):
    return hashlib.sha256(f"gtop-discord-user:{user_id}".encode()).hexdigest()


def gbop_pcm48_stereo_to_pcm24_mono(pcm: bytes):
    if not pcm:
        return b""

    src = array("h")
    src.frombytes(pcm)

    if sys.byteorder != "little":
        src.byteswap()

    usable = len(src) - (len(src) % 4)
    out = array("h")

    for i in range(0, usable, 4):
        value = (
            int(src[i])
            + int(src[i + 1])
            + int(src[i + 2])
            + int(src[i + 3])
        ) // 4

        value = max(-32768, min(32767, value))
        out.append(value)

    if sys.byteorder != "little":
        out.byteswap()

    return out.tobytes()


def gbop_pcm24_mono_to_pcm48_stereo(pcm: bytes):
    if not pcm:
        return b""

    src = array("h")
    src.frombytes(pcm)

    if sys.byteorder != "little":
        src.byteswap()

    if not src:
        return b""

    out = array("h")
    previous = int(src[0])

    for raw in src:
        current = int(raw)
        mid = (previous + current) // 2
        out.extend((mid, mid, current, current))
        previous = current

    if sys.byteorder != "little":
        out.byteswap()

    return out.tobytes()


class GBOPRealtimeAudioSource(discord.AudioSource):
    FRAME_BYTES = 3840
    BYTES_PER_MS = 48000 * 2 * 2 / 1000

    def __init__(self):
        self.buffer = bytearray()
        self.condition = threading.Condition()
        self.finished = False
        self.aborted = False
        self.drained = False
        self.played_bytes = 0

    def is_opus(self):
        return False

    @property
    def played_ms(self):
        return int(self.played_bytes / self.BYTES_PER_MS)

    def feed(self, pcm24_mono: bytes):
        pcm48 = gbop_pcm24_mono_to_pcm48_stereo(pcm24_mono)
        if not pcm48:
            return

        with self.condition:
            if self.finished or self.aborted:
                return
            self.buffer.extend(pcm48)
            self.condition.notify_all()

    def finish(self):
        with self.condition:
            self.finished = True
            self.condition.notify_all()

    def abort(self):
        with self.condition:
            self.aborted = True
            self.buffer.clear()
            self.condition.notify_all()

    def read(self):
        with self.condition:
            while (
                len(self.buffer) < self.FRAME_BYTES
                and not self.finished
                and not self.aborted
            ):
                self.condition.wait(timeout=0.25)

            if self.aborted:
                return b""

            if len(self.buffer) >= self.FRAME_BYTES:
                chunk = bytes(self.buffer[: self.FRAME_BYTES])
                del self.buffer[: self.FRAME_BYTES]
                self.played_bytes += len(chunk)
                return chunk

            if self.finished and self.buffer:
                chunk = bytes(self.buffer)
                self.buffer.clear()
                if len(chunk) < self.FRAME_BYTES:
                    chunk += b"\x00" * (self.FRAME_BYTES - len(chunk))
                self.played_bytes += len(chunk)
                return chunk

            self.drained = self.finished and not self.aborted
            return b""

    def cleanup(self):
        self.abort()


class GBOPOutputManager:
    def __init__(self, guild_id: int):
        self.guild_id = guild_id
        self.lock = asyncio.Lock()
        self.source = None
        self.session = None
        self.voice_client = None
        self.item_id = None

    async def interrupt(self, cancel_response=True):
        async with self.lock:
            source = self.source
            session = self.session
            voice_client = self.voice_client
            item_id = self.item_id

            played_ms = source.played_ms if source is not None else 0

            if source is not None:
                source.abort()

            if voice_client is not None and voice_client.is_playing():
                try:
                    if hasattr(voice_client, "stop_playing"):
                        voice_client.stop_playing()
                    else:
                        discord.VoiceClient.stop(voice_client)
                except Exception as exc:
                    print("[GBOP-RT] playback stop error:", type(exc).__name__, exc)

            if session is not None and cancel_response:
                await session.send_event({"type": "response.cancel"}, quiet=True)

                if item_id and played_ms > 0:
                    await session.send_event(
                        {
                            "type": "conversation.item.truncate",
                            "item_id": item_id,
                            "content_index": 0,
                            "audio_end_ms": played_ms,
                        },
                        quiet=True,
                    )

            self.source = None
            self.session = None
            self.voice_client = None
            self.item_id = None

    async def begin(self, session, voice_client, item_id):
        # Replacing playback for the same session is not a user interruption.
        # An unscoped response.cancel here cancels the NEW response whose first
        # audio chunk triggered begin(), including post-tool confirmations.
        await self.interrupt(cancel_response=self.session is not session)

        async with self.lock:
            source = GBOPRealtimeAudioSource()
            self.source = source
            self.session = session
            self.voice_client = voice_client
            self.item_id = item_id

            loop = asyncio.get_running_loop()

            def after_playback(error):
                loop.call_soon_threadsafe(self._playback_done, source, error)

            voice_client.play(source, after=after_playback)
            return source

    def _playback_done(self, source, error):
        if error:
            print("[GBOP-RT] Discord playback error:", repr(error))

        if self.source is source:
            delivery = getattr(self.session, 'market_delivery', None)
            if delivery is not None:
                delivery.playback_done(self.item_id, completed=bool(
                    not error and source.drained))
            self.source = None
            self.session = None
            self.voice_client = None
            self.item_id = None


def gbop_output_manager(channel_id: int):
    manager = GBOP_RT_OUTPUT_MANAGERS.get(channel_id)
    if manager is None:
        manager = GBOPOutputManager(channel_id)
        GBOP_RT_OUTPUT_MANAGERS[channel_id] = manager
    return manager


class GBOPRealtimeSession:
    def __init__(self, member: discord.Member, voice_client, loop):
        self.member = member
        self.voice_client = voice_client
        self.loop = loop
        self.websocket = None
        self.audio_queue = asyncio.Queue(maxsize=400)
        self.ready = asyncio.Event()
        self.closed = False
        self.runner = None
        self.last_error = None
        self.output_source = None
        self.output_item_id = None
        self.tool_output_pending = False
        self._tool_response_options = {}
        self._last_response_options = {}
        self._voice_turn_count = 0
        self._logged_audio_items = set()
        self.quota_blocked = False
        self.connection_blocked = False
        from gbop_voice_web.voice_diagnostics import RealtimeVoiceDiagnostics
        self.diagnostics = RealtimeVoiceDiagnostics()
        self.rate_limit_recovery = VoiceRateLimitRecovery(self)
        from gbop_voice_web.voice_work import VoiceToolWork
        self.tool_work = VoiceToolWork(self)
        from gbop_voice_web.market_conversation import MarketConversation, contextual_tools
        self.market_context = MarketConversation((GTOP_GUILD_ID, member.id, 'discord_voice'), auth_provider=(db, GTOP_GUILD_ID, member.id))
        from gbop_voice_web.response_delivery import MarketResponseDelivery
        self.market_delivery = MarketResponseDelivery(self.market_context,
            self._market_response_delivered)
        self.conversation_tools = contextual_tools(GBOP_AI_TOOLS)
        if any(tool.get('name') == 'get_economic_news' for tool in self.conversation_tools):
            from gbop_voice_web.news_recall import owner_news_tools
            self.conversation_tools = owner_news_tools(self.conversation_tools, member.id, GTOP_OWNER_USER_ID)
        self.recovery_tools = self.conversation_tools
        self.authorize_tool = lambda: asyncio.to_thread(
            member_access_error, db, GTOP_GUILD_ID, self.member.id, GTOP_OWNER_USER_ID)
        self._recovery_active = False

    def _market_response_delivered(self, generation):
        # Update retained evidence instructions without starting another reply.
        async def update():
            if (self.closed or self.websocket is None
                    or not self.market_context.current(generation)):
                return
            connection = self.websocket
            context = self.market_context
            prompt = await asyncio.to_thread(context.prompt)
            if (self.closed or self.websocket is not connection or self.market_context is not context
                    or not context.current(generation)):
                return
            await self.send_event({'type': 'session.update', 'session': {
                'type': 'realtime',
                'instructions': self._market_base_instructions + prompt,
            }}, quiet=True)
        asyncio.create_task(update())

    def instructions(self):
        # Do not pin journal prose/history in every voice response. All current
        # records remain available through the unchanged member-scoped tools.
        profile = get_profile(db, GTOP_GUILD_ID, self.member.id)
        from gbop_voice_web.midpoint_preferences import MIDPOINT_PROMPT, preference_context
        member_state = (market_clock() + "\n" + profile_context(profile)
                        + "\n" + preference_context(db, GTOP_GUILD_ID, self.member.id))
        self._market_base_instructions = (build_voice_instructions(CANONICAL_KNOWLEDGE, MARKET_PROMPT, member_state)
                                          + "\n\n" + MIDPOINT_PROMPT
                                          + "\n\nFor GTOP Glasses indicator support use get_glasses_help. Give one relevant step at a time.")
        if any(t.get('name') == 'get_economic_news' for t in getattr(self, 'conversation_tools', ())):
            self._market_base_instructions += "\n\n" + NEWS_PROMPT
        context = getattr(self, 'market_context', None)
        return self._market_base_instructions + (context.prompt() if context is not None else '')

    def session_update(self):
        return {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "model": GBOP_REALTIME_MODEL,
                "output_modalities": ["audio"],
                "instructions": self.instructions(),
                "tools": [{k: v for k, v in tool.items() if k != "strict"} for tool in getattr(self, "conversation_tools", GBOP_AI_TOOLS)],
                "tool_choice": "auto",
                "reasoning": {"effort": "low"},
                "max_output_tokens": GBOP_REALTIME_MAX_OUTPUT_TOKENS,
                "truncation": VOICE_TRUNCATION,
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "turn_detection": {
                            "type": "semantic_vad",
                            "eagerness": GBOP_VAD_EAGERNESS,
                            "create_response": True,
                            "interrupt_response": True,
                        },
                    },
                    "output": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "voice": GBOP_REALTIME_VOICE,
                    },
                },
            },
        }

    async def connect_ws(self):
        url = f"wss://api.openai.com/v1/realtime?model={GBOP_REALTIME_MODEL}"

        headers = {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "OpenAI-Safety-Identifier": gbop_safety_identifier(self.member.id),
        }

        kwargs = {
            "max_size": None,
            "compression": None,
            "ping_interval": 20,
            "ping_timeout": 20,
        }

        try:
            return await websockets.connect(
                url,
                additional_headers=headers,
                **kwargs,
            )
        except TypeError:
            return await websockets.connect(
                url,
                extra_headers=headers,
                **kwargs,
            )

    async def send_event(self, event, quiet=False):
        if self.websocket is None:
            return False
        if getattr(self, 'quota_blocked', False) or getattr(self, 'connection_blocked', False):
            return False

        try:
            await self.websocket.send(json.dumps(event))
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            if not quiet:
                print('[GBOP-RT] send error:')
            return False

    def enqueue_audio(self, pcm24_mono: bytes):
        if (self.closed or getattr(self, 'quota_blocked', False)
                or getattr(self, 'connection_blocked', False) or not pcm24_mono):
            return

        try:
            self.audio_queue.put_nowait(pcm24_mono)
        except asyncio.QueueFull:
            try:
                self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass

            try:
                self.audio_queue.put_nowait(pcm24_mono)
            except asyncio.QueueFull:
                pass

    async def sender_loop(self):
        # Discord stops delivering packets when a member stops speaking. Realtime
        # VAD needs actual silent PCM to end the turn; an empty queue is not audio.
        # Keep the queue waiter in a real Task so timeout/cancellation never
        # attempts to await the same coroutine object twice.
        silence_frames_left = 0
        pending_audio_get = None

        try:
            while not self.closed:
                if silence_frames_left:
                    if pending_audio_get is None:
                        pending_audio_get = asyncio.create_task(
                            self.audio_queue.get()
                        )

                    done, _ = await asyncio.wait(
                        {pending_audio_get},
                        timeout=0.1,
                    )

                    if done:
                        pending_audio_get = next(iter(done))
                        pcm = pending_audio_get.result()
                        pending_audio_get = None
                        silence_frames_left = 120
                    else:
                        pcm = bytes(4800)  # 100 ms, 24 kHz, mono, signed 16-bit PCM
                        silence_frames_left -= 1
                else:
                    pcm = await self.audio_queue.get()
                    silence_frames_left = 120

                ok = await self.send_event(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(pcm).decode("ascii"),
                    },
                    quiet=True,
                )
                if not ok:
                    raise RuntimeError("Realtime audio send failed.")
        finally:
            if pending_audio_get is not None and not pending_audio_get.done():
                pending_audio_get.cancel()
                await asyncio.gather(
                    pending_audio_get,
                    return_exceptions=True,
                )

    async def refresh_context(self):
        instructions = await asyncio.to_thread(self.instructions)
        await self.send_event(
            {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "instructions": instructions,
                },
            },
            quiet=True,
        )

    async def execute_tool(self, item):
        name = item.get("name")
        call_id = item.get("call_id")

        if not name or not call_id:
            return

        try:
            args = json.loads(item.get("arguments", "{}"))
        except Exception:
            args = {}

        started_at = time.monotonic()
        work = getattr(self, 'tool_work', None)
        scope = work.scope() if work is not None else None
        print("[GBOP-RT] tool call:", name)

        try:
            from gbop_voice_web.voice_runtime import guarded_voice_tool, voice_tool_operation_id
            operation_id = voice_tool_operation_id(self, call_id)
            async def run_current_tool():
                if work is not None and not work.current(scope):
                    return {'ok': False, 'error': 'This voice request is no longer current.'}
                context = getattr(self, 'market_context', None)
                if context is not None:
                    generation = context.generation
                    from gbop_voice_web.midpoint_preferences import bind_preference_args
                    return await asyncio.to_thread(context.run, name, args,
                        lambda tool, values: ai_execute_tool(self.member.id, tool,
                            bind_preference_args(context, tool, values, generation)),
                        generation=generation, operation_id=operation_id)
                return await asyncio.to_thread(ai_execute_tool, self.member.id, name, args)
            async def read_delivery_receipt(receipt_id):
                # Exact, member-scoped read only. Rebind current authorization in
                # the context before recovering an interrupted operation.
                context = getattr(self, 'market_context', None)
                status_args = {'kind': 'all', 'receipt_id': receipt_id}
                if context is not None:
                    return await asyncio.to_thread(context.run, 'get_delivery_status', status_args,
                        lambda tool, values: ai_execute_tool(self.member.id, tool, values),
                        generation=context.generation)
                return await asyncio.to_thread(ai_execute_tool, self.member.id,
                                               'get_delivery_status', status_args)
            runner = lambda: guarded_voice_tool(self, name, args, call_id, run_current_tool,
                is_current=(lambda: work.current(scope)) if work is not None else None,
                receipt_reader=read_delivery_receipt)
            result = await work.run_tool(scope, runner) if work is not None else await runner()
        except Exception as exc:
            from gbop_voice_web.voice_runtime import JOURNAL_WRITE_NAMES
            if name in JOURNAL_WRITE_NAMES:
                # Diagnose failure classes without logging arguments, prose,
                # member identities or exception bodies from external services.
                print('[GBOP-JOURNAL-ERROR]', name, 'exception_type=', type(exc).__name__, flush=True)
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if work is not None and not work.current(scope):
            return
        original_chars = len(json.dumps(result))
        voice_result = voice_tool_payload(name, result)
        output = json.dumps(voice_result, separators=(",", ":"))
        print("[GBOP-RT-TOOL]", name, "duration_ms=", round((time.monotonic() - started_at) * 1000),
              "result_chars=", original_chars, "voice_chars=", len(output))
        from gbop_voice_web.market_scope_log import market_scope_log
        scope_log = market_scope_log(name, args, result, voice_result)
        if scope_log is not None:
            print("[GBOP-MARKET-SCOPE]", json.dumps(scope_log, separators=(",", ":")))

        if work is not None:
            work.result_sending(call_id)
        sent = await self.send_event(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                },
            }
        )
        if sent is False or (work is not None and not work.current(scope)):
            return
        from gbop_voice_web.voice_runtime import delivery_result_reported, journal_write_result_reported
        delivery_result_reported(self, result)
        journal_write_result_reported(self, name, call_id, voice_result)

        if name in ('get_midpoint_preference', 'save_midpoint_preference') and result.get('ok'):
            # Update the existing voice session so the next answer uses the new
            # label, without reconnecting or changing any speech/model settings.
            await self.refresh_context()
            if work is not None and not work.current(scope):
                return
        context = getattr(self, 'market_context', None)
        from gbop_voice_web.market_conversation import SCOPED_TOOLS
        from gbop_voice_web.journal_discard import DISCARD_NAMES
        if (context is not None and name in SCOPED_TOOLS | DISCARD_NAMES
                and result.get('status') != 'stale_market_context'):
            # Keep verified facts AND unresolved requested scope outside the
            # truncatable conversation. An unavailable NAS night must not leave
            # an older BTC review pinned as if it answered the new request.
            # This updates existing session instructions; no extra provider call.
            connection = self.websocket
            generation = context.generation
            prompt = await asyncio.to_thread(context.prompt)
            if (self.closed or self.websocket is not connection or not context.current(generation)
                    or work is not None and not work.current(scope)):
                return
            await self.send_event({'type': 'session.update', 'session': {
                'type': 'realtime',
                'instructions': self._market_base_instructions + prompt,
            }}, quiet=True)
            if work is not None and not work.current(scope):
                return
        self.tool_output_pending = True
        if (result.get('ok') and (
                name == 'review_market_contexts'
                or name == 'review_market_session'
                and voice_result.get('voice_view', {}).get('kind') == 'shift_overview'
                or name == 'review_other_market_ranges'
                and voice_result.get('voice_view', {}).get('kind') == 'other_range_followup')):
            # Audio tokens share this limit: live shift replies repeatedly hit 700.
            # Expand only this evidence-backed recap, not every reply.
            self._tool_response_options = {'max_output_tokens': max(GBOP_REALTIME_MAX_OUTPUT_TOKENS, 2200)}
        # The verified result is already in the conversation. Rebuilding every
        # profile/journal/coach snapshot here delayed the reply and busted caches.

    async def receiver_loop(self):
        from gbop_voice_web.voice_diagnostics import RealtimeVoiceDiagnostics
        from gbop_voice_web.voice_quota import block_for_quota
        diagnostics = getattr(self, 'diagnostics', None)
        if diagnostics is None:
            diagnostics = self.diagnostics = RealtimeVoiceDiagnostics()
        async for raw in self.websocket:
            try:
                event = json.loads(raw)
            except Exception:
                continue
            if not isinstance(event, dict):
                continue

            event_type = event.get("type", "")
            # Provider metadata is observation data. Malformed shapes must not
            # bypass accounting or crash the interruption/control loop.
            response_value = event.get('response')
            malformed = response_value is not None and not isinstance(response_value, dict)
            if isinstance(response_value, dict):
                identifier = response_value.get('id')
                malformed |= identifier is not None and not isinstance(identifier, str)
                for field in ('metadata', 'status_details'):
                    value = response_value.get(field)
                    malformed |= value is not None and not isinstance(value, dict)
                details = response_value.get('status_details')
                if isinstance(details, dict):
                    error_value = details.get('error')
                    malformed |= error_value is not None and not isinstance(error_value, dict)
                metadata = response_value.get('metadata')
                if isinstance(metadata, dict):
                    token = metadata.get('gbop_request')
                    malformed |= token is not None and not isinstance(token, str)
            for field in ('response_id', 'item_id', 'transcript'):
                value = event.get(field)
                malformed |= value is not None and not isinstance(value, str)
            item = event.get('item')
            malformed |= item is not None and not isinstance(item, dict)
            if isinstance(item, dict):
                for field in ('call_id', 'name', 'arguments'):
                    value = item.get(field)
                    malformed |= value is not None and not isinstance(value, str)
            error_value = event.get('error')
            malformed |= error_value is not None and not isinstance(error_value, dict)
            if malformed:
                diagnostics.observe(event, stale=True)
                continue
            work = getattr(self, 'tool_work', None)
            accepted = work is None or work.accepts(event)
            diagnostics.observe(event, stale=not accepted)
            # Quota is an account condition, including when its failed response
            # was superseded. Stop before waiting for another speech turn.
            quota_error = event.get('error') if event_type == 'error' else None
            if event_type == 'response.done':
                details = (event.get('response') or {}).get('status_details') or {}
                quota_error = details.get('error') if isinstance(details, dict) else None
            if await block_for_quota(self, quota_error):
                return
            if not accepted:
                response = event.get('response') or {}
                if (event_type == 'response.created' and response.get('id')
                        and work.stale_request(response)):
                    diagnostics.mark_stale(response['id'], 'stale_request')
                    await self.send_event({'type': 'response.cancel', 'response_id': response['id']}, quiet=True)
                continue

            if event_type == "session.updated":
                self.ready.set()
                print('[GBOP-RT-EVENT] session.updated:')
                continue

            if event_type == "error":
                error = event.get("error") or {}
                self.last_error = error.get("message") or str(error)
                print('[GBOP-RT] API error:')
                self.rate_limit_recovery.failed(error)
                continue

            if event_type == "input_audio_buffer.speech_started":
                delivery = getattr(self, 'market_delivery', None)
                if delivery is not None:
                    delivery.cancel()
                if work is not None:
                    work.cancel(preserve_read_status=True, member_speech=True)
                self.rate_limit_recovery.cancel(reset=True)
                self._recovery_active = False
                self.tool_output_pending = False
                self._tool_response_options = {}
                self._last_response_options = {}
                self._voice_turn_count += 1
                context = getattr(self, 'market_context', None)
                if context is not None:
                    context.begin_turn()
                if work is not None:
                    work.recover_reads()
                    work.recover_delivery()
                    work.recover_writes()
                print('[GBOP-RT-EVENT] speech_started:')
                # OpenAI's Realtime server already cancels the active response
                # when interrupt_response=True. Locally stop Discord playback
                # immediately, but do NOT send a second response.cancel/truncate
                # from here: that races the server-side cancellation and can
                # produce delayed/stale replies after natural barge-in.
                manager = gbop_output_manager(self.voice_client.channel.id)
                source = manager.source

                if source is not None:
                    source.abort()

                vc = manager.voice_client
                if vc is not None and vc.is_playing():
                    try:
                        if hasattr(vc, "stop_playing"):
                            vc.stop_playing()
                        else:
                            discord.VoiceClient.stop(vc)
                    except Exception as exc:
                        print('[GBOP-RT] local barge-in stop error:')

                manager.source = None
                manager.session = None
                manager.voice_client = None
                manager.item_id = None
                self.output_source = None
                self.output_item_id = None
                continue

            if event_type == "input_audio_buffer.speech_stopped":
                print('[GBOP-RT-EVENT] speech_stopped:')
                continue

            if event_type == "response.created":
                self.rate_limit_recovery.cancel()
                response = event.get("response") or {}
                if work is not None:
                    work.response_created(response)
                print('[GBOP-RT-EVENT] response.created:')
                continue

            if event_type == "response.output_audio.delta":
                delta = event.get("delta")
                if not delta:
                    continue

                try:
                    pcm24 = base64.b64decode(delta)
                except Exception:
                    continue

                item_id = event.get("item_id")
                delivery = getattr(self, 'market_delivery', None)
                if delivery is not None:
                    delivery.started(item_id, event.get('response_id'))
                manager = gbop_output_manager(self.voice_client.channel.id)

                if item_id not in self._logged_audio_items:
                    self._logged_audio_items.add(item_id)
                    print('[GBOP-RT-EVENT] output_audio.start:')

                if self.output_source is None or self.output_item_id != item_id:
                    self.output_source = await manager.begin(
                        self,
                        self.voice_client,
                        item_id,
                    )
                    self.output_item_id = item_id

                self.output_source.feed(pcm24)
                continue

            if event_type == "response.output_audio.done":
                item_id = event.get("item_id")
                print('[GBOP-RT-EVENT] output_audio.done:')
                if item_id in self._logged_audio_items:
                    self._logged_audio_items.discard(item_id)
                if self.output_source is not None and self.output_item_id == item_id:
                    self.output_source.finish()
                    self.output_source = None
                    self.output_item_id = None
                continue

            if event_type == "response.output_audio_transcript.done":
                transcript = (event.get("transcript", "") or "").strip()
                delivery = getattr(self, 'market_delivery', None)
                if delivery is not None:
                    delivery.transcript(event.get('item_id'), transcript, event.get('response_id'))
                if transcript:
                    await asyncio.to_thread(ai_save_message, self.member.id, "assistant", transcript)
                continue

            if event_type == "response.output_item.done":
                item = event.get("item") or {}
                if item.get("type") == "function_call":
                    if work is not None:
                        work.start(item)
                    else:
                        await self.execute_tool(item)
                continue

            if event_type == "response.done":
                response = event.get("response") or {}
                status = response.get("status")
                delivery = getattr(self, 'market_delivery', None)
                if delivery is not None:
                    delivery.response_done(response)
                if work is not None:
                    work.response_done(response)
                if status == "failed":
                    error = (response.get("status_details") or {}).get("error") or {}
                    self.last_error = ("OpenAI voice rate limit reached. Wait briefly before retrying."
                                       if error.get("code") == "rate_limit_exceeded"
                                       else "Voice response failed: " + str(error.get("code", "unknown")))
                    self.tool_output_pending = False
                    self.rate_limit_recovery.failed(error)
                elif status == "completed":
                    self.last_error = None
                    # A tool-only response is not the recovered answer yet.
                    # Keep the turn's retry budget across its tool continuations.
                    self.rate_limit_recovery.cancel(reset=not (
                        self.tool_output_pending or (work is not None and work.pending)))
                elif status == "cancelled":
                    self.tool_output_pending = False
                    self.rate_limit_recovery.cancel()
                print('[GBOP-RT-EVENT] response.done:')

                if (self.tool_output_pending and status not in ("cancelled", "failed")
                        and (work is None or not work.pending)):
                    from gbop_voice_web.voice_work import continue_tool_response
                    await continue_tool_response(self)

    async def run(self):
        from gbop_voice_web.voice_runtime import VoiceConnectionRejected
        from gbop_voice_web.voice_quota import voice_blocked, block_for_connection
        backoff = 1.0

        while not self.closed and not voice_blocked(self):
            self.ready.clear()
            receiver = sender = None

            try:
                diagnostics = getattr(self, 'diagnostics', None)
                if diagnostics is not None:
                    diagnostics.connection_attempt()
                print('[GBOP-RT] connecting:')
                self.websocket = await self.connect_ws()
                from gbop_voice_web.voice_runtime import bind_voice_tool_connection
                await bind_voice_tool_connection(self)
                if diagnostics is not None:
                    diagnostics.connected()
                self.last_error = None

                receiver = asyncio.create_task(self.receiver_loop())

                self._recovery_active = False
                update = await asyncio.to_thread(self.session_update)
                print("[GBOP-VOICE-POLICY] compact-v1 instructions_chars=",
                      len(update["session"]["instructions"]), "tools=", len(update["session"]["tools"]),
                      "max_output_tokens=", GBOP_REALTIME_MAX_OUTPUT_TOKENS,
                      "vad_eagerness=", GBOP_VAD_EAGERNESS)
                print("[GBOP-RT-CONTEXT] instructions_chars=", len(update['session']['instructions']),
                      "history_token_limit=", VOICE_TRUNCATION['token_limits']['post_instructions'])
                await self.send_event(update)
                await asyncio.wait_for(self.ready.wait(), timeout=10)

                sender = asyncio.create_task(self.sender_loop())

                print('[GBOP-RT] READY:')

                done, pending = await asyncio.wait(
                    {receiver, sender},
                    return_when=asyncio.FIRST_COMPLETED,
                )

                for task in pending:
                    task.cancel()

                for task in done:
                    exc = task.exception()
                    if exc is not None:
                        raise exc

                backoff = 1.0

            except asyncio.CancelledError:
                break

            except VoiceConnectionRejected:
                if diagnostics is not None:
                    diagnostics.connection_failed()
                block_for_connection(self)
                break

            except Exception as exc:
                if voice_blocked(self):
                    break
                if diagnostics is not None:
                    diagnostics.connection_failed()
                self.last_error = f"{type(exc).__name__}: {exc}"
                print('[GBOP-RT] session error:')

                if self.closed:
                    break

                await asyncio.sleep(backoff)
                backoff = min(8.0, backoff * 2)

            finally:
                if diagnostics is not None:
                    diagnostics.disconnected('quota_exhausted' if getattr(self, 'quota_blocked', False)
                                             else 'session_closed' if self.closed else 'connection_lost')
                self.market_delivery.cancel()
                self.rate_limit_recovery.cancel(reset=True)
                self.tool_work.cancel()
                children = [task for task in (receiver, sender) if task is not None]
                for task in children:
                    task.cancel()
                if children:
                    await asyncio.gather(*children, return_exceptions=True)
                ws = self.websocket
                self.websocket = None
                self.ready.clear()

                if ws is not None:
                    try:
                        await asyncio.wait_for(ws.close(), timeout=4)
                    except Exception:
                        pass

    def stop(self):
        """Stop model work and audio synchronously, before any network cleanup."""
        self.closed = True
        context = getattr(self, 'market_context', None)
        if context is not None:
            context.close()
        self.rate_limit_recovery.cancel(reset=True)
        self.tool_work.cancel()

        if self.runner is not None:
            self.runner.cancel()

        if self.output_source is not None:
            self.output_source.abort()

    async def close(self):
        self.stop()
        ws = self.websocket
        self.websocket = None

        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass


class GBOPRealtimeManager:
    def __init__(self):
        self.sessions = {}
        self.paused = set()

    def key(self, member):
        return (member.guild.id, member.id)

    async def get_session(self, member, voice_client, loop):
        key = self.key(member)
        if (key in self.paused or voice_client.channel.id in GBOP_RT_STOPPING
                or not in_voice_channel(member, voice_client)):
            return None
        owner = private_room_owner(voice_client.channel)
        if owner is not None and owner != member.id:
            return None
        session = self.sessions.get(key)

        if session is not None and not session.closed:
            if session.voice_client.channel.id != voice_client.channel.id:
                await self.close_member(member)
                session = None
            else:
                session.voice_client = voice_client
                return session

        lock = GBOP_RT_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            GBOP_RT_LOCKS[key] = lock

        async with lock:
            if (key in self.paused or voice_client.channel.id in GBOP_RT_STOPPING
                or not in_voice_channel(member, voice_client)):
                return None
            session = self.sessions.get(key)

            if session is not None and not session.closed:
                session.voice_client = voice_client
                return session

            session = GBOPRealtimeSession(member, voice_client, loop)
            self.sessions[key] = session
            session.runner = asyncio.create_task(session.run())
            return session

    async def preconnect_channel(self, voice_client, loop):
        for member in getattr(voice_client.channel, "members", []):
            if member.bot:
                continue

            try:
                allowed, _ = gbop_voice_member_allowed(member)
            except Exception:
                allowed = False

            if allowed:
                await self.get_session(member, voice_client, loop)

    async def feed(self, member, voice_client, pcm24, loop):
        try:
            allowed, _ = gbop_voice_member_allowed(member)
        except Exception:
            return

        if not allowed:
            return

        session = await self.get_session(member, voice_client, loop)
        if session is not None and self.key(member) not in self.paused:
            session.enqueue_audio(pcm24)

    async def close_member(self, member):
        key = self.key(member)
        session = self.sessions.pop(key, None)
        if session is not None:
            session.stop()
            manager = GBOP_RT_OUTPUT_MANAGERS.get(session.voice_client.channel.id)
            work = [session.close()]
            if manager is not None and manager.session is session:
                if manager.source is not None:
                    manager.source.abort()
                work.append(manager.interrupt(cancel_response=False))
            await asyncio.wait_for(asyncio.gather(*work, return_exceptions=True), timeout=4)

    async def pause_member(self, member):
        self.paused.add(self.key(member))
        await self.close_member(member)

    async def close_guild(self, guild_id: int):
        self.paused.difference_update({key for key in self.paused if key[0] == guild_id})
        keys = [key for key in self.sessions if key[0] == guild_id]

        for key in keys:
            session = self.sessions.pop(key, None)
            if session is not None:
                await session.close()

        channels = [channel_id for channel_id, manager in GBOP_RT_OUTPUT_MANAGERS.items()
                    if manager.voice_client and manager.voice_client.guild.id == guild_id]
        for channel_id in channels:
            await self.close_channel(channel_id)

    def detach_channel(self, channel_id):
        """Release state and silence every session before awaiting a websocket."""
        keys = [key for key, session in self.sessions.items()
                if session.voice_client.channel.id == channel_id]
        sessions = [self.sessions.pop(key) for key in keys]
        for session in sessions:
            session.stop()
        manager = GBOP_RT_OUTPUT_MANAGERS.pop(channel_id, None)
        if manager is not None and manager.source is not None:
            manager.source.abort()
        sink = GBOP_RT_SINKS.pop(channel_id, None)
        if sink is not None:
            sink.cleanup()
        return sessions, manager

    async def close_detached(self, state):
        sessions, manager = state
        work = [session.close() for session in sessions]
        if manager is not None:
            work.append(manager.interrupt(cancel_response=False))
        if work:
            await asyncio.wait_for(asyncio.gather(*work, return_exceptions=True), timeout=4)

    async def close_channel(self, channel_id):
        await self.close_detached(self.detach_channel(channel_id))


GBOP_REALTIME_MANAGER = GBOPRealtimeManager()


class GBOPRealtimeSink(voice_recv.AudioSink):
    def __init__(self, loop, voice_client):
        super().__init__()
        self.loop = loop
        self.voice_client_ref = voice_client
        self.closed = False

    def wants_opus(self):
        return False

    def write(self, user, data):
        if self.closed:
            return

        if isinstance(user, discord.Member):
            member = user
        else:
            member = self.voice_client_ref.guild.get_member(
                getattr(user, "id", 0)
            )

        if member is None or member.bot:
            return

        pcm48 = getattr(data, "pcm", None)
        if not pcm48:
            return

        pcm24 = gbop_pcm48_stereo_to_pcm24_mono(pcm48)
        if not pcm24:
            return

        asyncio.run_coroutine_threadsafe(
            GBOP_REALTIME_MANAGER.feed(
                member,
                self.voice_client_ref,
                pcm24,
                self.loop,
            ),
            self.loop,
        )

    def cleanup(self):
        self.closed = True


def gbop_start_realtime_listener(voice_client):
    if not isinstance(voice_client, voice_recv.VoiceRecvClient):
        raise RuntimeError(
            "GBOP is not connected with a receive-capable voice client."
        )

    if voice_client.is_listening():
        voice_client.stop_listening()

    loop = asyncio.get_running_loop()
    sink = GBOPRealtimeSink(loop, voice_client)

    GBOP_RT_SINKS[voice_client.channel.id] = sink

    def after(error):
        print("[GBOP-RT] Discord receive listener ended:", repr(error))

    voice_client.listen(sink, after=after)

    asyncio.create_task(
        GBOP_REALTIME_MANAGER.preconnect_channel(
            voice_client,
            loop,
        )
    )

    print("[GBOP-RT] realtime Discord audio bridge ACTIVE")


async def gbop_voice_health_text(interaction):
    guild = interaction.guild
    vc = gbop_member_voice_client(interaction.user) if guild else None

    session = None
    if guild is not None:
        session = GBOP_REALTIME_MANAGER.sessions.get(
            (guild.id, interaction.user.id)
        )

    return "\n".join(
        [
            "**GBOP Realtime Voice Health**",
            f"Discord connected: **{bool(vc and vc.is_connected())}**",
            (
                f"Receive-capable: "
                f"**{isinstance(vc, voice_recv.VoiceRecvClient) if vc else False}**"
            ),
            (
                f"Discord listening: "
                f"**{bool(vc and isinstance(vc, voice_recv.VoiceRecvClient) and vc.is_listening())}**"
            ),
            (
                f"Voice sink: "
                f"**{type(GBOP_RT_SINKS.get(vc.channel.id)).__name__ if vc and GBOP_RT_SINKS.get(vc.channel.id) else 'None'}**"
            ),
            f"Realtime model: **{GBOP_REALTIME_MODEL}**",
            f"Realtime voice: **{GBOP_REALTIME_VOICE}**",
            f"VAD: **semantic_vad / {GBOP_VAD_EAGERNESS}**",
            f"Max response tokens: **{GBOP_REALTIME_MAX_OUTPUT_TOKENS}**",
            f"Your session exists: **{session is not None}**",
            f"Your WebSocket ready: **{bool(session and session.ready.is_set())}**",
            f"Your voice paused for API credits: **{bool(session and getattr(session, 'quota_blocked', False))}**",
            f"Your voice paused for access verification: **{bool(session and getattr(session, 'connection_blocked', False))}**",
            f"Detected voice turns: **{session._voice_turn_count if session else 0}**",
            f"Receive decoded frames: **{GBOP_RX_STATS.get('decoded', 0)}**",
            f"Receive DAVE errors: **{GBOP_RX_STATS.get('dave_errors', 0)}**",
            f"Receive padded frames: **{GBOP_RX_STATS.get('padded', 0)}**",
            f"Receive padding errors: **{GBOP_RX_STATS.get('padding_errors', 0)}**",
            f"Receive Opus errors: **{GBOP_RX_STATS.get('opus_errors', 0)}**",
            (
                f"Your last error: "
                f"**{session.last_error if session and session.last_error else 'None'}**"
            ),
        ]
    )


async def gbop_disconnect_idle_voice(vc):
    """Stop costly work now; disconnect independently of room/history cleanup."""
    channel_id = vc.channel.id
    GBOP_RT_STOPPING.add(channel_id)
    try:
        try:
            if vc.is_listening():
                vc.stop_listening()
            if hasattr(vc, "stop_playing"):
                vc.stop_playing()
            else:
                discord.VoiceClient.stop(vc)
        except Exception as exc:
            print("[GBOP-HANGUP] Audio stop:", type(exc).__name__, flush=True)
        state = GBOP_REALTIME_MANAGER.detach_channel(channel_id)

        async def finish_realtime():
            try:
                await GBOP_REALTIME_MANAGER.close_detached(state)
            except Exception as exc:
                print("[GBOP-HANGUP] Realtime cleanup:", type(exc).__name__, flush=True)
        task = asyncio.create_task(finish_realtime())
        GBOP_RT_CLEANUP_TASKS.add(task)
        task.add_done_callback(GBOP_RT_CLEANUP_TASKS.discard)
        try:
            await asyncio.wait_for(vc.disconnect(force=True), timeout=5)
        except Exception as exc:
            # Keep a still-connected slot reserved, rather than handing an active
            # Discord connection to another member. All AI work is already off.
            print("[GBOP-HANGUP] Discord disconnect:", type(exc).__name__, flush=True)
        if not vc.is_connected() and vc.guild.voice_client is vc:
            vc.cleanup()
    finally:
        GBOP_RT_STOPPING.discard(channel_id)


async def gbop_cleanup_private_room(guild, channel_id, token):
    if token is None:
        room = guild.get_channel(channel_id)
        owner = private_room_owner(room) if room else None
        if owner is not None and not any(not person.bot for person in room.members):
            GBOP_PRIVATE_ROOMS.notices[(guild.id, owner)] = (
                "Room kept: this existing room's ownership and history need review before deletion.")
        return
    async with gbop_voice_control_lock(guild.id):
        try:
            await asyncio.wait_for(GBOP_PRIVATE_ROOMS.remove_if_empty(
                guild, channel_id, token,
                lambda room_id: any(vc.channel.id == room_id
                                    for vc in gbop_voice_connections(guild.id))), timeout=4)
        except Exception as exc:
            GBOP_PRIVATE_ROOMS.keep(token[0], "Discord could not safely remove it. Run `/meet` to reuse it.")
            print("[GBOP-HANGUP] Room retained:", type(exc).__name__, flush=True)


async def gbop_connect_member_voice(member, channel):
    """Shared connection path for an explicit command or private-room entry."""
    async with gbop_voice_control_lock(member.guild.id):
        current = getattr(getattr(member, 'voice', None), 'channel', None)
        if current is None or current.id != channel.id:
            raise RuntimeError("You left the voice channel before GBOP could join.")
        owner = private_room_owner(channel)
        if owner is not None and owner != member.id:
            raise RuntimeError("This is another member's private GBOP room. Use `/gbop action:room` for yours.")
        voice_guild = pick_voice_guild(GBOP_VOICE_CLIENTS, member.guild.id, channel.id)
        if voice_guild is None:
            raise RuntimeError("All GBOP Discord voice slots are in use. Try again later or use browser voice.")
        channel = voice_guild.get_channel(channel.id)
        if channel is None:
            raise RuntimeError("Your room is not visible to the available voice bot yet.")
        permissions = channel.permissions_for(voice_guild.me)
        if not (permissions.view_channel and permissions.connect and permissions.speak):
            raise RuntimeError("I need View Channel, Connect and Speak permissions in your voice channel.")
        vc = voice_guild.voice_client
        if vc is not None and not isinstance(vc, voice_recv.VoiceRecvClient):
            await vc.disconnect(force=True)
            await GBOP_REALTIME_MANAGER.close_channel(channel.id)
            vc = None
        if vc is None:
            vc = await channel.connect(cls=voice_recv.VoiceRecvClient)
        # Voice handshakes can take seconds; don't start listening after a quick exit.
        if not in_voice_channel(member, vc):
            if not any(not person.bot for person in channel.members):
                await vc.disconnect(force=True)
                await GBOP_REALTIME_MANAGER.close_channel(channel.id)
            raise RuntimeError("You left the voice channel before GBOP could start.")
        GBOP_REALTIME_MANAGER.paused.discard((member.guild.id, member.id))
        if not vc.is_listening():
            gbop_start_realtime_listener(vc)
        session = await GBOP_REALTIME_MANAGER.get_session(member, vc, asyncio.get_running_loop())
        return channel, session


async def gbop_autojoin_private_room(member, channel):
    if member.guild.id != GTOP_GUILD_ID or not private_room_autojoin_allowed(member, channel):
        return
    # /meet handles its own move and readiness reply. The gateway still performs
    # old-room cleanup, but must not start a second join or send a duplicate DM.
    meeting_lock = GBOP_MEETING_LOCKS.get((member.guild.id, member.id))
    if meeting_lock is not None and meeting_lock.locked():
        return
    allowed, _ = await asyncio.to_thread(gbop_voice_member_allowed, member)
    if not allowed:
        return
    try:
        channel, session = await gbop_connect_member_voice(member, channel)
        if session is not None:
            await asyncio.wait_for(session.ready.wait(), timeout=12)
            print("[GBOP-AUTOJOIN] Private-room voice ready.", flush=True)
    except Exception as exc:
        print("[GBOP-AUTOJOIN] Private-room start failed:", type(exc).__name__, str(exc), flush=True)
        # Only notify the requesting room owner while they are still there.
        current = getattr(getattr(member, 'voice', None), 'channel', None)
        if current and current.id == channel.id:
            try:
                message = ("GBOP is in your room but the AI connection is still starting. "
                           "Check `/gbop action:status`." if isinstance(exc, asyncio.TimeoutError)
                           else f"GBOP could not auto-join your private room: {exc}")
                await member.send(message, view=gbop_private_voice_view(channel))
            except Exception:
                pass


@tree.command(
    name="voice",
    description="Start GBOP's live Realtime AI in your current voice channel.",
    guild=GUILD,
)
async def voice(interaction: discord.Interaction):
    if not await require_member(interaction):
        return

    await interaction.response.defer(ephemeral=True, thinking=True)

    member = interaction.user
    voice_state = getattr(member, "voice", None)
    channel = voice_state.channel if voice_state else None

    if channel is None:
        await interaction.followup.send(
            "Join a Discord voice channel first, then run `/voice`.",
            ephemeral=True,
        )
        return

    try:
        channel, session = await gbop_connect_member_voice(member, channel)
        from gbop_voice_web.voice_quota import resume_after_quota, voice_blocked
        if session is not None and voice_blocked(session):
            await resume_after_quota(session)

        if session is None:
            await interaction.followup.send(
                "Your voice session is paused or you left the channel. Join your room and use `/gbop` again.",
                ephemeral=True)
            return
        if session is not None:
            try:
                await asyncio.wait_for(session.ready.wait(), timeout=12)
            except asyncio.TimeoutError:
                if voice_blocked(session):
                    from gbop_voice_web.voice_quota import QUOTA_NOTICE, ACCESS_NOTICE
                    await interaction.followup.send(
                        QUOTA_NOTICE if getattr(session, 'quota_blocked', False) else ACCESS_NOTICE,
                        ephemeral=True)
                    return
                await interaction.followup.send(
                    "I'm in your channel, but the AI connection isn't ready yet. "
                    "Use `/gbop action:status` to check or `/voicehealth` for diagnostics. "
                    "Text and slash commands remain available.", ephemeral=True)
                return

    except Exception as exc:
        await interaction.followup.send(
            (
                "❌ GBOP could not start Realtime voice.\n"
                f"`{type(exc).__name__}: {exc}`"
            ),
            view=gbop_private_voice_view(),
            ephemeral=True,
        )
        return

    await interaction.followup.send(
        (
            f"🎙️ **GBOP Realtime AI is active in {channel.mention}.**\n\n"
            "While `/voice` is active, speech from authorized GTOP members "
            "in this voice channel is treated as conversation with GBOP and "
            "is streamed to OpenAI in real time. GBOP does not intentionally "
            "save the raw audio.\n\n"
            "Speak naturally—no wake word is needed. If GBOP is talking, "
            "just interrupt it by speaking.\n"
            "Use `/gbop action:pause` to pause your listening, "
            "`/gbop action:resume` to return, or `/gbop action:help` for examples. "
            "Everyone here can hear voice replies; use DMs for private details."
        ),
        ephemeral=True,
    )


@tree.command(
    name="voiceoff",
    description="Stop GBOP Realtime voice and leave the voice channel.",
    guild=GUILD,
)
async def voiceoff(interaction: discord.Interaction):
    if not await require_member(interaction):
        return

    await interaction.response.defer(ephemeral=True, thinking=False)

    guild = interaction.guild
    vc = gbop_member_voice_client(interaction.user) if guild else None
    if vc is None and guild and is_owner(interaction.user):
        vc = next(iter(gbop_voice_connections(guild.id)), None)

    if vc is None:
        await interaction.followup.send(
            "GBOP is not connected to voice.",
            ephemeral=True,
        )
        return

    if not is_owner(interaction.user) and not in_voice_channel(interaction.user, vc):
        await interaction.followup.send(
            "Join GBOP's voice channel before ending its session.", ephemeral=True)
        return

    shutdown_notes = []

    # Stop receive immediately and mark the sink closed so no new audio can
    # enqueue while shutdown is in progress.
    try:
        if isinstance(vc, voice_recv.VoiceRecvClient) and vc.is_listening():
            vc.stop_listening()
    except Exception as exc:
        shutdown_notes.append(f"listener stop: {type(exc).__name__}")

    channel_id = vc.channel.id
    sink = GBOP_RT_SINKS.pop(channel_id, None)
    if sink is not None:
        try:
            sink.cleanup()
        except Exception as exc:
            shutdown_notes.append(f"sink cleanup: {type(exc).__name__}")

    # Leaving Discord is the priority. Do not let Realtime/WebSocket cleanup
    # keep GBOP stuck in the voice channel.
    try:
        await asyncio.wait_for(vc.disconnect(force=True), timeout=5.0)
        print("[GBOP-VOICEOFF] Discord voice disconnected.")
    except asyncio.TimeoutError:
        shutdown_notes.append("Discord disconnect timed out")
        print("[GBOP-VOICEOFF] Discord disconnect timed out.")
    except Exception as exc:
        shutdown_notes.append(f"Discord disconnect: {type(exc).__name__}")
        print(
            "[GBOP-VOICEOFF] Discord disconnect error:",
            type(exc).__name__,
            exc,
        )

    # Realtime cleanup is secondary and bounded. A stuck websocket/output
    # manager must never prevent the Discord disconnect above.
    try:
        await asyncio.wait_for(
            GBOP_REALTIME_MANAGER.close_channel(channel_id),
            timeout=4.0,
        )
        print("[GBOP-VOICEOFF] Realtime sessions closed.")
    except asyncio.TimeoutError:
        shutdown_notes.append("Realtime cleanup timed out")
        print("[GBOP-VOICEOFF] Realtime cleanup timed out; disconnect already sent.")
    except Exception as exc:
        shutdown_notes.append(f"Realtime cleanup: {type(exc).__name__}")
        print(
            "[GBOP-VOICEOFF] Realtime cleanup error:",
            type(exc).__name__,
            exc,
        )

    # Discord.py should clear guild.voice_client after disconnect. If it did
    # not, report that explicitly instead of pretending shutdown succeeded.
    still_connected = vc.is_connected()

    if still_connected:
        details = "; ".join(shutdown_notes) or "voice client still reports connected"
        await interaction.followup.send(
            f"⚠️ GBOP voice shutdown was requested, but Discord still reports her connected. ({details})",
            ephemeral=True,
        )
        return

    note = ""
    if shutdown_notes:
        note = "\nCleanup notes: " + "; ".join(shutdown_notes)

    await interaction.followup.send(
        "🔇 GBOP Realtime voice stopped and left the channel." + note,
        ephemeral=True,
    )


def gbop_private_voice_view(room=None):
    view = discord.ui.View(timeout=300)
    if room is not None:
        # Navigation remains usable after the five-minute callback view expires.
        view.add_item(discord.ui.Button(
            label="Open my private Discord room", style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{room.guild.id}/{room.id}",
        ))
    else:
        create_room = discord.ui.Button(label="Open my private Discord room", style=discord.ButtonStyle.primary)
        async def open_room(interaction):
            await gbop_control.callback(interaction, action="room")
        create_room.callback = open_room
        view.add_item(create_room)
    view.add_item(discord.ui.Button(
        label="Open my private GBOP session", style=discord.ButtonStyle.link,
        url="https://gbop.onrender.com/",
    ))
    return view


async def gbop_private_room(interaction, *, announce=True, prefer_temporary=False):
    # Keep the old keyword for callers; temporary preference never overrides reuse.
    guild, member = interaction.guild, interaction.user
    async with gbop_voice_control_lock(guild.id):
        # The gateway cache and cleanup provenance can both be empty after a
        # reconnect/restart. Recheck Discord's stored channels before every
        # serialized request instead of depending on gateway cache delivery.
        channels = await asyncio.wait_for(guild.fetch_channels(), timeout=10)
        bot_members = [bot_member for bot in GBOP_VOICE_CLIENTS
                       if bot.user and (bot_member := guild.get_member(bot.user.id)) is not None]
        try:
            room = select_private_room(channels, guild, member, bot_members, GBOP_PRIVATE_ROOMS)
        except PrivateRoomAccessError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        if room is None and not guild.me.guild_permissions.manage_channels:
            await interaction.followup.send(
                "Creating a private Discord room needs the GBOP bot role to have **Manage Channels**. "
                "The server owner can enable that; browser voice is available now.",
                view=gbop_private_voice_view(), ephemeral=True)
            return
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
            member: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, use_voice_activation=True),
        }
        for bot in GBOP_VOICE_CLIENTS:
            if bot.user and (bot_member := guild.get_member(bot.user.id)) is not None:
                overwrites[bot_member] = discord.PermissionOverwrite(
                    view_channel=True, connect=True, speak=True, use_voice_activation=True)
        try:
            if room is None:
                # Temporary rooms are voice-only: member records/photos stay in
                # DMs and the database, never in disposable channel text.
                for overwrite in overwrites.values():
                    overwrite.send_messages = False
                    overwrite.send_messages_in_threads = False
                    overwrite.create_public_threads = False
                    overwrite.create_private_threads = False
                for target, overwrite in overwrites.items():
                    if getattr(target, 'bot', False):
                        overwrite.read_message_history = True
                name = "gbop-private-" + re.sub(r"\s+", "-", member.display_name.lower())[:65]
                room = await guild.create_voice_channel(
                    name=name, overwrites=overwrites, reason="Member requested a private GBOP room")
                GBOP_PRIVATE_ROOMS.created(room, member)
            else:
                print("[GBOP-PRIVATE-ROOM] Reused verified private room without editing permissions.", flush=True)
        except discord.Forbidden:
            print("[GBOP-PRIVATE-ROOM] Discord denied private room creation.", flush=True)
            await interaction.followup.send(
                "Discord blocked GBOP from setting up the private room. The server owner should check "
                "GTOP Bot's **Manage Channels**, **View Channel**, **Connect**, **Speak** and "
                "**Use Voice Activity** permissions. Then run `/gbop action:room` again.",
                view=gbop_private_voice_view(room), ephemeral=True)
            return
        GBOP_PRIVATE_ROOMS.reserve(room, member)
    if not announce:
        return room
    await interaction.followup.send(
        f"Your room is {room.mention}. **Open it below and join voice—GBOP joins you automatically.** "
        "New temporary rooms clear after hang-up when empty; use `/meet` next time. "
        "Existing rooms or rooms with messages are kept. Server administrators can still access them.\n"
        "Entering your private room starts GBOP listening and sends your speech to OpenAI. "
        "Use `/gbop action:pause` to pause or leave the room to end your session.\n"
        "Discord and browser voice use your same member profile, saved trades and journals. "
        "Use one voice connection at a time for yourself; another member can use theirs independently.",
        view=gbop_private_voice_view(room), ephemeral=True)
    return room


async def gbop_start_private_meeting(interaction):
    member = interaction.user
    room = await gbop_private_room(interaction, announce=False, prefer_temporary=True)
    if room is None:
        return
    view = gbop_private_voice_view(room)
    notice = (
        "Server administrators can still access the room. Your speech is sent to OpenAI "
        "while GBOP is listening; normal API usage charges apply. "
        "Use `/gbop action:pause` to pause or leave voice to end your session. "
        "Empty temporary rooms clear after hang-up; saved journals/photos stay. "
        "Existing rooms and rooms with messages are preserved."
    )
    room_notice = GBOP_PRIVATE_ROOMS.notice(interaction.guild.id, member.id)
    if room_notice:
        notice += " " + room_notice
    if not private_room_autojoin_allowed(member, room):
        await interaction.followup.send(
            "Your room's private permissions changed. Ask the server owner to restore them, "
            "then run `/meet` again.", ephemeral=True)
        return
    current = getattr(getattr(member, "voice", None), "channel", None)
    if current is None:
        # Discord cannot connect a member's microphone from a text command.
        await interaction.followup.send(
            f"Your private meeting is ready in {room.mention}. **Open it below and join voice; "
            "GBOP joins automatically.** No second command is needed.\n" + notice,
            view=view, ephemeral=True)
        return
    if current.id != room.id:
        try:
            await member.move_to(room, reason="Member requested /meet with GBOP")
        except discord.HTTPException as exc:
            if is_discord_rate_limit(exc):
                raise
            await interaction.followup.send(
                f"Your private room is {room.mention}, but Discord could not move you. "
                "**Open it below and join voice; GBOP joins automatically.** "
                "Automatic moves need GBOP's **Move Members** permission.\n" + notice,
                view=view, ephemeral=True)
            return
        # REST success can arrive before the gateway updates Member.voice. Wait
        # without holding the guild lock so old-room cleanup can release its slot.
        async def moved():
            while True:
                channel = getattr(getattr(member, "voice", None), "channel", None)
                if channel is None or channel.id != current.id:
                    return channel
                await asyncio.sleep(0.1)
        try:
            destination = await asyncio.wait_for(moved(), timeout=5)
        except asyncio.TimeoutError:
            destination = None
        if destination is None or destination.id != room.id:
            await interaction.followup.send(
                f"I couldn't confirm your move to {room.mention}. Open the room and join voice "
                "to start GBOP, or run `/meet` again once you're connected.\n" + notice,
                view=view, ephemeral=True)
            return
    # Check again after the move, before listening. Never silently start in a
    # room whose access changed while Discord was processing the request.
    if not private_room_autojoin_allowed(member, room):
        await interaction.followup.send(
            "Your room's private permissions changed. GBOP has not started listening. "
            "Ask the server owner to restore them, then run `/meet` again.", ephemeral=True)
        return
    try:
        room, session = await gbop_connect_member_voice(member, room)
    except Exception as exc:
        if is_discord_rate_limit(exc):
            raise
        await report_command_error(interaction, exc, GBOP_DISCORD_COOLDOWN, view=view)
        return
    if session is None:
        await interaction.followup.send(
            "Your meeting did not start because you left voice or the session is paused. "
            "Run `/meet` when you're ready.", view=view, ephemeral=True)
        return
    try:
        await asyncio.wait_for(session.ready.wait(), timeout=12)
    except asyncio.TimeoutError:
        await interaction.followup.send(
            f"GBOP is in {room.mention}, but the AI connection is still starting. "
            "Use `/gbop action:status` to check.\n" + notice, view=view, ephemeral=True)
        return
    if not in_voice_channel(member, session.voice_client):
        await interaction.followup.send(
            "You left the private meeting before GBOP was ready. Run `/meet` when you're ready.",
            view=view, ephemeral=True)
        return
    await interaction.followup.send(
        f"🎙️ **You and GBOP are ready in {room.mention}.** Speak naturally.\n" + notice,
        view=view, ephemeral=True)


@tree.command(name="meet", description="Start a private voice meeting with GBOP.", guild=GUILD)
async def meet(interaction: discord.Interaction):
    if not await require_member(interaction):
        return
    if not await acknowledge_private_meeting(interaction, GBOP_DISCORD_COOLDOWN):
        return
    key = (interaction.guild.id, interaction.user.id)
    await run_private_meeting(
        interaction, gbop_start_private_meeting,
        GBOP_MEETING_LOCKS.setdefault(key, asyncio.Lock()), GBOP_DISCORD_COOLDOWN)


@tree.command(name="gbop", description="Open private browser voice, call GBOP into a channel, or get help.", guild=GUILD)
async def gbop_control(
    interaction: discord.Interaction,
    action: Literal["join", "room", "private", "pause", "resume", "status", "leave", "help"] = "join",
):
    if action in {"join", "resume"}:
        await voice.callback(interaction)
        return
    if action == "leave":
        await voiceoff.callback(interaction)
        return
    if not await require_member(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=False)
    if action == "room":
        key = (interaction.guild.id, interaction.user.id)
        await run_private_meeting(
            interaction, gbop_private_room,
            GBOP_MEETING_LOCKS.setdefault(key, asyncio.Lock()), GBOP_DISCORD_COOLDOWN)
    elif action == "private":
        await interaction.followup.send(
            "Open your own browser voice session below and sign in with **your own Discord account**. "
            "Allow microphone access, then connect. Each member opens their own session; "
            "you don't need to wait for the Discord voice channel.\n"
            "Disconnect browser voice when finished. If you are already using GBOP in a server "
            "voice channel, pause that listening with `/gbop action:pause` first.",
            view=gbop_private_voice_view(), ephemeral=True)
    elif action == "help":
        await interaction.followup.send(VOICE_HELP, view=gbop_private_voice_view(), ephemeral=True)
    elif action == "pause":
        await GBOP_REALTIME_MANAGER.pause_member(interaction.user)
        await interaction.followup.send(
            "Your GBOP listening is paused. Other members can continue. "
            "Use `/gbop action:resume` when ready.", ephemeral=True)
    else:
        vc = gbop_member_voice_client(interaction.user)
        session = GBOP_REALTIME_MANAGER.sessions.get((interaction.guild.id, interaction.user.id))
        paused = (interaction.guild.id, interaction.user.id) in GBOP_REALTIME_MANAGER.paused
        quota_blocked = bool(session and getattr(session, 'quota_blocked', False))
        connection_blocked = bool(session and getattr(session, 'connection_blocked', False))
        status = ("paused: API credits unavailable" if quota_blocked
                  else "paused: access verification unavailable" if connection_blocked else "paused" if paused
                  else "ready" if session and session.ready.is_set() else "not connected yet")
        where = vc.channel.mention if vc and vc.is_connected() else "not in a voice channel"
        await interaction.followup.send(
            f"GBOP: {where}. Your voice session: **{status}**.\n"
            f"Discord slots connected: **{len(gbop_voice_connections(interaction.guild.id))}**. "
            f"Bot identities ready here: **{sum(bot.is_ready() and bot.get_guild(interaction.guild.id) is not None for bot in GBOP_VOICE_CLIENTS)}**.\n"
            "Use `/gbop` to connect, or `/gbop action:help` for examples.\n"
            + GBOP_PRIVATE_ROOMS.notice(interaction.guild.id, interaction.user.id), ephemeral=True)


@client.event
async def on_voice_state_update(member, before, after):
    if before.channel == after.channel:
        return
    if member.bot:
        own_bot = any(bot.user and member.id == bot.user.id for bot in GBOP_VOICE_CLIENTS)
        if own_bot and before.channel and after.channel is None:
            async with gbop_voice_control_lock(member.guild.id):
                # Delayed disconnect events must not close a newer connection.
                if not any(vc.channel.id == before.channel.id
                           for vc in gbop_voice_connections(member.guild.id)):
                    await GBOP_REALTIME_MANAGER.close_channel(before.channel.id)
            await gbop_cleanup_private_room(
                member.guild, before.channel.id, GBOP_PRIVATE_ROOMS.token(before.channel.id))
        return
    if after.channel is not None:
        GBOP_PRIVATE_ROOMS.entered(after.channel, member)
    previous = before.channel
    token = GBOP_PRIVATE_ROOMS.token(previous.id) if previous else None
    async with gbop_voice_control_lock(member.guild.id):
        current = getattr(getattr(member, 'voice', None), 'channel', None)
        # A queued leave event can run after the member has already rejoined.
        if previous and (current is None or current.id != previous.id):
            owner_left = private_room_owner(previous) == member.id
            disconnected = False
            for vc in gbop_voice_connections(member.guild.id):
                if vc.channel.id != previous.id:
                    continue
                channel = member.guild.get_channel(previous.id)
                if channel and (owner_left or not any(not person.bot for person in channel.members)):
                    await gbop_disconnect_idle_voice(vc)
                    disconnected = True
            session = GBOP_REALTIME_MANAGER.sessions.get((member.guild.id, member.id))
            if not disconnected and session and session.voice_client.channel.id == previous.id:
                try:
                    await GBOP_REALTIME_MANAGER.close_member(member)
                except Exception as exc:
                    print("[GBOP-HANGUP] Member cleanup:", type(exc).__name__, flush=True)
    if previous:
        await gbop_cleanup_private_room(member.guild, previous.id, token)
    current = getattr(getattr(member, 'voice', None), 'channel', None)
    if after.channel is not None and current is not None and current.id == after.channel.id:
        await gbop_autojoin_private_room(member, after.channel)


@tree.command(
    name="voicehealth",
    description="Show GBOP Realtime voice diagnostics.",
    guild=GUILD,
)
async def voicehealth(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=False)

    member = interaction.user
    if not (is_owner(member) or has_member_role(member)):
        await interaction.followup.send(
            "You do not have access to GBOP voice diagnostics.",
            ephemeral=True,
        )
        return

    try:
        text = await gbop_voice_health_text(interaction)
    except Exception as exc:
        text = f"❌ Voice health failed:\n`{type(exc).__name__}: {exc}`"

    await interaction.followup.send(text, ephemeral=True)


@tree.command(
    name="realtimehealth",
    description="Alias for GBOP Realtime voice diagnostics.",
    guild=GUILD,
)
async def realtimehealth(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=False)

    try:
        text = await gbop_voice_health_text(interaction)
    except Exception as exc:
        text = f"❌ Realtime health failed:\n`{type(exc).__name__}: {exc}`"

    await interaction.followup.send(text, ephemeral=True)


@tree.error
async def gbop_tree_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
):
    original = getattr(error, "original", error)
    await report_command_error(interaction, original, GBOP_DISCORD_COOLDOWN)


async def gbop_voice_readiness_monitor():
    # A configured token alone does not prove the helper joined this server.
    # Inspect cached state only; never make API calls or print credentials/audio.
    previous = None
    while True:
        snapshot = voice_readiness(GBOP_VOICE_CLIENTS, GTOP_GUILD_ID)
        if snapshot != previous:
            print("[GBOP-VOICE-READINESS] " + json.dumps(snapshot, sort_keys=True), flush=True)
            previous = snapshot
        await asyncio.sleep(10)


async def gbop_run_clients():
    async def run_helper():
        helper = GBOP_VOICE_CLIENTS[1]
        try:
            await helper.start(GBOP_VOICE_HELPER_TOKEN)
        except Exception as exc:
            # A helper login problem must not take the primary bot offline.
            logging.error("GBOP second voice slot unavailable (%s). Check helper setup.", type(exc).__name__)
        finally:
            await helper.close()

    helper_task = asyncio.create_task(run_helper()) if len(GBOP_VOICE_CLIENTS) > 1 else None
    readiness_task = asyncio.create_task(gbop_voice_readiness_monitor())
    try:
        await client.start(DISCORD_TOKEN)
    finally:
        await client.close()
        if helper_task:
            helper_task.cancel()
            await asyncio.gather(helper_task, return_exceptions=True)
        readiness_task.cancel()
        await asyncio.gather(readiness_task, return_exceptions=True)


if __name__ == "__main__":
    print("[GBOP-STARTUP] bot.py launched; connecting to Discord.")
    asyncio.run(gbop_run_clients())
