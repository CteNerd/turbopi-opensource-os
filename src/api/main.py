#!/usr/bin/env python3
"""
TurboPi API Backend Service (Skeleton)

This is a minimal skeleton implementation that provides:
- Health endpoint at /health
- Basic logging
- Configuration loading from environment variables
"""

import os
import sys
import json
import logging
import subprocess
import time
import urllib.request
import urllib.error
import urllib.parse
import threading
import re
import asyncio
import base64
import io
import tarfile
import tempfile
from ssl import SSLError as ssl_error
from typing import Optional, Dict
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone

try:
    from websockets.legacy.server import serve as ws_serve
    WS_IMPORT_ERROR = None
except Exception as exc:
    ws_serve = None
    WS_IMPORT_ERROR = exc

# Add control/HAL imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from config import (ConfigError, active_config, arm_block_reason, config_file_mode, get_config, pending_restart,
                    reload_error, startup_config)
from config import load_text as _load_config_text
from control import ControlArbiter, ControlWebSocketBridge, FollowBehavior, TargetObservation
from hal import CameraError, FakeCameraHAL, OpenCVCameraHAL
from hal.camera import CameraCalibration
from camera.upstream import CameraUpstream, UpstreamError
from security.auth import ClientStore
from security.service import AuthService
from security.tls import make_http_server, require_transport
from security.wsguard import MessageGuard

# Import wake word engine and command parser (add path for imports)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'voice'))
try:
    from wake_word import WakeWordConfig, WakeWordEngine
    WAKE_WORD_AVAILABLE = True
except ImportError:
    WAKE_WORD_AVAILABLE = False
    # Note: This warning is logged before logging.basicConfig() in main()
    # It will use default logging configuration (stderr) but this is acceptable
    # as it only occurs during module import if wake_word is not available
    logging.warning("Wake word engine not available")

try:
    from command_intent import CommandIntentParser
    COMMAND_PARSER_AVAILABLE = True
except ImportError:
    COMMAND_PARSER_AVAILABLE = False
    logging.warning("Command intent parser not available")

try:
    from tts_provider import OpenAITTSProvider, TTSError
    TTS_AVAILABLE = True
except ImportError:
    TTS_AVAILABLE = False
    TTSError = Exception
    logging.warning("TTS provider not available")


SYSTEM_ACTION_DELAY_SECONDS = 0.5
MJPEG_BOUNDARY = 'frame'
DEFAULT_VIDEO_STREAM_SECONDS = 15.0
SERVICE_STATE_CACHE_TTL_SECONDS = 2.0
FALLBACK_JPEG_BYTES = base64.b64decode(
    '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAAQABADASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xAAVEAEBAAAAAAAAAAAAAAAAAAAAAf/aAAwDAQACEAMQAAAByA//xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAEFAqf/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAEDAQE/AYf/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAECAQE/AYf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAY/Aqf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAE/Idf/2gAMAwEAAgADAAAAED//xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAEDAQE/EH//xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAECAQE/EH//xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAE/EH//2Q=='
)

_SERVICE_STATE_CACHE = {'timestamp': 0.0, 'states': {}}
_SERVICE_STATE_CACHE_LOCK = threading.Lock()
_SCHEDULE_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
_MAX_UPDATE_CONFIG_BODY_BYTES = 4096
_MAX_HEAD_BODY_BYTES = 512
_CONVERSATION_GUARDRAIL_PATTERNS = (
    r'\bestop\b',
    r'\bemergency\s+stop\b',
    r'\bdisarm\b',
    r'\barm\b',
    r'\bfollow\b',
    r'\bdrive\b',
    r'\bmove\b',
)


def is_valid_control_ws_origin(origin: Optional[str], host_header: Optional[str], ui_port: int) -> bool:
    """Validate websocket control connections come from same-host UI origin."""
    if not origin or not host_header:
        return False

    parsed_origin = urllib.parse.urlparse(origin)
    if parsed_origin.scheme not in ('http', 'https') or not parsed_origin.hostname:
        return False

    request_host = host_header.split(':', 1)[0].lower()
    if parsed_origin.hostname.lower() != request_host:
        return False

    return parsed_origin.port == ui_port


def _cfg(key: str):
    """Read one key from the active validated runtime config (S1-2).

    Uses the last-known-good snapshot: source changes are re-validated, but a
    failed reload keeps the previous snapshot (reported in /health) rather than
    raising, so STOP, E-STOP and disarm requests are never blocked by a bad edit.
    """
    return active_config()[key]


def _signing_required() -> bool:
    """Same policy as the updater (E5.6): unsigned is a development-only exception, honoured only in SIM mode."""
    off = str(_cfg('UPDATER_REQUIRE_SIGNED')).strip().lower() in ('0', 'false', 'no', 'off')
    return not (off and str(_cfg('JARVIS_MODE')).strip().upper() == 'SIM')


#: Fallback version when neither the release symlink nor VERSION is available.
#: Single source of truth for the default; tests assert against this constant.
DEFAULT_VERSION = '0.1.18'


def get_current_version() -> str:
    """
    Get the current version by reading the current release symlink.
    
    The version is determined from /opt/turbopi/current which points to
    /opt/turbopi/releases/<version>. Falls back to VERSION env var for
    non-standard deployments.
    
    Returns:
        Current version string
    """
    try:
        current_link = '/opt/turbopi/current'
        if os.path.islink(current_link):
            target = os.readlink(current_link)
            # Extract version from path like /opt/turbopi/releases/0.1.4
            version = os.path.basename(target)
            if version:
                return version
    except Exception:
        pass  # Fall through to environment variable
    
    return _cfg('VERSION') or DEFAULT_VERSION


def redact_secrets(text: str) -> str:
    """Redact common secret patterns from logs/config text."""
    patterns = [
        (r'(OPENAI_API_KEY\s*=\s*)([^\s\n]+)', r'\1***REDACTED***'),
        (r'(password\s*[=:]\s*)([^\s\n]+)', r'\1***REDACTED***'),
        (r'(wpa_passphrase\s*=\s*)([^\s\n]+)', r'\1***REDACTED***'),
        (r'(Authorization:\s*Bearer\s+)([^\s\n]+)', r'\1***REDACTED***'),
        (r'(api[_-]?key\s*[=:]\s*)([^\s\n]+)', r'\1***REDACTED***'),
        (r'("(?:password|token|api_key)"\s*:\s*")([^"]+)(")', r'\1***REDACTED***\3'),
    ]
    redacted = text
    for pattern, replacement in patterns:
        redacted = re.sub(pattern, replacement, redacted, flags=re.IGNORECASE)
    return redacted


def _safe_run(command, timeout: int = 3) -> str:
    """Run system commands safely and return output text."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        return (result.stdout or '').strip()
    except Exception:
        return ''


def _service_state(service_name: str) -> str:
    """Return systemd service state string for diagnostics."""
    value = _safe_run(['systemctl', 'is-active', service_name], timeout=2)
    return value or 'unknown'


def _cached_service_states() -> Dict[str, str]:
    """Cache service state lookups briefly to avoid repeated shelling per /health poll."""
    now = time.monotonic()
    with _SERVICE_STATE_CACHE_LOCK:
        age = now - _SERVICE_STATE_CACHE['timestamp']
        if age <= SERVICE_STATE_CACHE_TTL_SECONDS and _SERVICE_STATE_CACHE['states']:
            return dict(_SERVICE_STATE_CACHE['states'])

        # Query all required services in one systemctl invocation.
        service_names = ['turbopi-api', 'turbopi-ui', 'turbopi-updater', 'turbopi-wake-word']
        raw_states = _safe_run(['systemctl', 'is-active', *service_names], timeout=2)
        lines = [line.strip() for line in raw_states.splitlines() if line.strip()]
        mapped = ['unknown'] * len(service_names)
        for idx in range(min(len(lines), len(service_names))):
            mapped[idx] = lines[idx]

        states = {
            'api': mapped[0],
            'ui': mapped[1],
            'updater': mapped[2],
            'wake_word': mapped[3],
        }
        _SERVICE_STATE_CACHE['timestamp'] = now
        _SERVICE_STATE_CACHE['states'] = states
        return dict(states)


def _candidate_config_valid(updated_lines, config_path) -> bool:
    """A persisted config must pass the strict validator before it replaces the file (#101).

    Refusing here leaves the existing file untouched, so a bad edit can never
    produce a file that the service's ExecStartPre check would then reject.
    """
    try:
        _load_config_text(''.join(updated_lines), source=config_path)
    except ConfigError as exc:
        logging.warning('Refusing to persist: candidate configuration is invalid (%s)', exc)
        return False
    return True


def persist_wake_word_config(wake_word: Optional[str], enabled: Optional[bool]) -> bool:
    """Persist wake-word settings to config.env while preserving unrelated keys."""
    config_path = _cfg('CONFIG_ENV_PATH')
    existing_lines = []
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as handle:
                existing_lines = handle.readlines()
        except Exception:
            logging.exception('Failed reading update config file for persistence')
            return False

    replacements = {}
    if wake_word is not None:
        replacements['WAKE_WORD'] = wake_word
    if enabled is not None:
        replacements['WAKE_WORD_ENABLED'] = 'true' if enabled else 'false'

    if not replacements:
        return True

    seen = set()
    updated_lines = []
    for line in existing_lines:
        if '=' not in line or line.lstrip().startswith('#'):
            updated_lines.append(line)
            continue

        key, _sep, _value = line.partition('=')
        clean_key = key.strip()
        if clean_key in replacements:
            updated_lines.append(f'{clean_key}={replacements[clean_key]}\n')
            seen.add(clean_key)
        else:
            updated_lines.append(line)

    for key, value in replacements.items():
        if key not in seen:
            updated_lines.append(f'{key}={value}\n')

    if config_file_mode():
        # JARVIS_CONFIG_FILE is authoritative and read-only to the service (#101).
        return False
    if not _candidate_config_valid(updated_lines, config_path):
        return False

    try:
        if os.path.exists(config_path):
            # Rewrite existing config in-place so we do not require directory write access.
            with open(config_path, 'r+', encoding='utf-8') as handle:
                handle.seek(0)
                handle.writelines(updated_lines)
                handle.truncate()
                handle.flush()
                os.fsync(handle.fileno())
            return True

        config_dir = os.path.dirname(config_path)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        with open(config_path, 'w', encoding='utf-8') as handle:
            handle.writelines(updated_lines)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except Exception:
        logging.exception('Failed writing persisted update configuration')
        return False


def _validated_update_channel(raw: Optional[str]) -> str:
    channel = (raw or 'stable').strip().lower()
    if channel != 'stable':
        return 'stable'
    return channel


def _validated_update_schedule_utc(raw: Optional[str]) -> str:
    candidate = (raw or '03:00').strip()
    if _SCHEDULE_HHMM_RE.match(candidate):
        return candidate
    return '03:00'


def get_update_config() -> Dict[str, object]:
    """Return runtime update configuration with safe defaults."""
    auto_update = bool(_cfg('AUTO_UPDATE'))
    channel = _validated_update_channel(_cfg('AUTO_UPDATE_CHANNEL'))
    schedule_utc = _validated_update_schedule_utc(_cfg('AUTO_UPDATE_SCHEDULE_UTC'))
    return {
        'auto_update': auto_update,
        'channel': channel,
        'schedule_utc': schedule_utc,
    }


def persist_update_config(
    *,
    auto_update: Optional[bool] = None,
    channel: Optional[str] = None,
    schedule_utc: Optional[str] = None,
) -> bool:
    """Persist update settings to config.env while preserving unrelated keys."""
    config_path = _cfg('CONFIG_ENV_PATH')
    existing_lines = []
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as handle:
                existing_lines = handle.readlines()
        except Exception:
            return False

    replacements = {}
    if auto_update is not None:
        replacements['AUTO_UPDATE'] = 'true' if auto_update else 'false'
    if channel is not None:
        replacements['AUTO_UPDATE_CHANNEL'] = channel
    if schedule_utc is not None:
        replacements['AUTO_UPDATE_SCHEDULE_UTC'] = schedule_utc

    if not replacements:
        return True

    seen = set()
    updated_lines = []
    for line in existing_lines:
        if '=' not in line or line.lstrip().startswith('#'):
            updated_lines.append(line)
            continue

        key, _sep, _value = line.partition('=')
        clean_key = key.strip()
        if clean_key in replacements:
            updated_lines.append(f'{clean_key}={replacements[clean_key]}\n')
            seen.add(clean_key)
        else:
            updated_lines.append(line)

    for key, value in replacements.items():
        if key not in seen:
            updated_lines.append(f'{key}={value}\n')

    if config_file_mode():
        # JARVIS_CONFIG_FILE is authoritative and read-only to the service (#101).
        return False
    if not _candidate_config_valid(updated_lines, config_path):
        return False

    try:
        if os.path.exists(config_path):
            # Rewrite existing config in-place so API services can persist settings when
            # file permissions allow writes but /etc directory remains read-only.
            with open(config_path, 'r+', encoding='utf-8') as handle:
                handle.seek(0)
                handle.writelines(updated_lines)
                handle.truncate()
                handle.flush()
                os.fsync(handle.fileno())
            return True

        config_dir = os.path.dirname(config_path)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        with open(config_path, 'w', encoding='utf-8') as handle:
            handle.writelines(updated_lines)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except Exception:
        return False


def conversation_guardrail_triggered(message: str, parser: Optional['CommandIntentParser']) -> bool:
    """Return True when a message looks like a control/action command.

    Conversation endpoint must stay isolated from motion/control pathways.
    """
    text = (message or '').strip().lower()
    if not text:
        return False

    if parser is not None:
        try:
            intent = parser.parse(text)
            if intent.is_valid() and intent.command.value in ('STOP', 'FOLLOW'):
                return True
        except Exception:
            pass

    return any(re.search(pattern, text) for pattern in _CONVERSATION_GUARDRAIL_PATTERNS)


def generate_conversation_reply(message: str) -> str:
    """Generate a conversational response using OpenAI when configured.

    Falls back to deterministic local replies if cloud inference is unavailable.
    """
    api_key = (_cfg('OPENAI_API_KEY') or '').strip()
    if not api_key:
        return (
            "I can chat about system status and setup help. "
            "Voice commands that control motion stay isolated from conversation for safety."
        )

    payload = {
        'model': _cfg('CONVERSATION_MODEL'),
        'messages': [
            {
                'role': 'system',
                'content': (
                    'You are TurboPi assistant. Keep responses concise, helpful, and safe. '
                    'Never provide direct motor-control execution steps. '
                    'If asked for movement/control, direct users to dedicated control endpoints/UI.'
                ),
            },
            {'role': 'user', 'content': message},
        ],
        'temperature': 0.3,
    }

    req = urllib.request.Request(
        'https://api.openai.com/v1/chat/completions',
        data=json.dumps(payload).encode('utf-8'),
        method='POST',
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            data = json.loads(response.read().decode('utf-8'))
            choices = data.get('choices') or []
            if not choices:
                return 'I could not generate a response right now.'
            content = (choices[0].get('message') or {}).get('content', '').strip()
            return content or 'I could not generate a response right now.'
    except Exception:
        return (
            "I am temporarily unable to reach the conversation provider. "
            "Please try again in a moment."
        )


def _disk_usage(path: str = '/') -> Dict[str, float]:
    """Return disk usage stats in MB for the provided mount path."""
    try:
        stat = os.statvfs(path)
        total = (stat.f_blocks * stat.f_frsize) / (1024 * 1024)
        free = (stat.f_bavail * stat.f_frsize) / (1024 * 1024)
        used = total - free
        return {
            'total_mb': round(total, 1),
            'used_mb': round(used, 1),
            'free_mb': round(free, 1),
        }
    except Exception:
        return {'total_mb': 0.0, 'used_mb': 0.0, 'free_mb': 0.0}


def _memory_usage() -> Dict[str, float]:
    """Return memory stats in MB parsed from /proc/meminfo when available."""
    try:
        with open('/proc/meminfo', 'r', encoding='utf-8') as handle:
            content = handle.read()
        total_match = re.search(r'^MemTotal:\s+(\d+)\s+kB$', content, flags=re.MULTILINE)
        avail_match = re.search(r'^MemAvailable:\s+(\d+)\s+kB$', content, flags=re.MULTILINE)
        if not total_match or not avail_match:
            return {'total_mb': 0.0, 'used_mb': 0.0, 'available_mb': 0.0}
        total = int(total_match.group(1)) / 1024.0
        available = int(avail_match.group(1)) / 1024.0
        used = total - available
        return {
            'total_mb': round(total, 1),
            'used_mb': round(used, 1),
            'available_mb': round(available, 1),
        }
    except Exception:
        return {'total_mb': 0.0, 'used_mb': 0.0, 'available_mb': 0.0}


def build_health_snapshot() -> Dict[str, object]:
    """Build expanded health payload for API and diagnostics bundle."""
    uptime_seconds = 0.0
    try:
        with open('/proc/uptime', 'r', encoding='utf-8') as handle:
            uptime_seconds = float(handle.readline().split()[0])
    except Exception:
        uptime_seconds = 0.0

    cpu_temp = None
    try:
        with open('/sys/class/thermal/thermal_zone0/temp', 'r', encoding='utf-8') as handle:
            cpu_temp = float(handle.read().strip()) / 1000.0
    except Exception:
        cpu_temp = None

    return {
        'status': 'ok',
        'uptime': uptime_seconds,
        'cpu_temp': cpu_temp,
        'version': get_current_version(),
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'memory': _memory_usage(),
        'disk': _disk_usage('/'),
        'services': _cached_service_states(),
        'battery': _battery_health(),
        # S1-2: a failed config reload keeps the last-known-good snapshot active.
        'config_reload_error': reload_error(),
        # CR-03: restart-required keys edited but not applied (names only).
        'config_restart_required': list(pending_restart()),
    }


def _battery_health() -> Dict[str, object]:
    """Battery block for /health (S1-3). Simulated in SIM; never physical protection."""
    arbiter = APIHandler._control_arbiter
    if arbiter is None:
        return {'state': 'UNKNOWN', 'reason': 'control_not_started', 'physical_protection_verified': False}
    try:
        return arbiter.get_state().battery
    except Exception:
        logging.exception('Battery health snapshot failed')
        return {'state': 'UNKNOWN', 'reason': 'snapshot_failed', 'physical_protection_verified': False}


def build_diagnostics_bundle() -> bytes:
    """Create gzipped tar diagnostics bundle with redacted logs/config."""
    health_snapshot = build_health_snapshot()
    # File mode: the authoritative source is JARVIS_CONFIG_FILE (#101); legacy mode keeps the old path.
    config_path = os.environ.get('JARVIS_CONFIG_FILE') if config_file_mode() else _cfg('DIAGNOSTICS_CONFIG_PATH')
    config_raw = ''
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as handle:
                config_raw = handle.read()
        except Exception:
            config_raw = ''

    journal_output = _safe_run(
        ['journalctl', '--no-pager', '-n', '300', '-u', 'turbopi-api', '-u', 'turbopi-ui', '-u', 'turbopi-updater'],
        timeout=5,
    )

    files = {
        'health.json': json.dumps(health_snapshot, indent=2),
        'config.env.redacted': redact_secrets(config_raw),
        'logs/systemd.log.redacted': redact_secrets(journal_output),
        'meta.txt': 'TurboPi diagnostics bundle\nContains redacted support data.\n',
    }

    with tempfile.TemporaryDirectory() as tmp_dir:
        for name, content in files.items():
            abs_path = os.path.join(tmp_dir, name)
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, 'w', encoding='utf-8') as handle:
                handle.write(content)

        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as tar_handle:
            for name in files:
                tar_handle.add(os.path.join(tmp_dir, name), arcname=name)
        return buffer.getvalue()


def normalize_version(version: str) -> tuple:
    """
    Normalize a version string to a tuple for comparison.
    
    Handles versions like '0.1.0', '0.1.0-dev', 'v0.1.0'
    
    Args:
        version: Version string to normalize
        
    Returns:
        Tuple of (major, minor, patch) integers
    """
    # Remove 'v' prefix if present
    version = version.lstrip('v')
    
    # Remove pre-release suffix (e.g., '-dev', '-alpha', '-beta')
    version = version.split('-')[0]
    
    # Split into parts
    parts = version.split('.')
    
    # Convert to integers, pad with zeros if needed
    try:
        major = int(parts[0]) if len(parts) > 0 else 0
        minor = int(parts[1]) if len(parts) > 1 else 0
        patch = int(parts[2]) if len(parts) > 2 else 0
        return (major, minor, patch)
    except (ValueError, IndexError):
        # If parsing fails, return (0, 0, 0)
        return (0, 0, 0)


def is_newer_version(current: str, latest: str) -> bool:
    """
    Compare two version strings to determine if latest is newer than current.
    
    Args:
        current: Current version string
        latest: Latest version string
        
    Returns:
        True if latest is newer than current, False otherwise
    """
    current_tuple = normalize_version(current)
    latest_tuple = normalize_version(latest)
    return latest_tuple > current_tuple


def fetch_latest_stable_release() -> Optional[Dict]:
    """
    Fetch the latest stable release information from GitHub API.
    
    Returns:
        Dictionary with 'version', 'url', and 'checksum' keys, or None if fetch fails
        or if essential fields are missing from the response
    """
    # Overridable so tests use a deterministic local fixture (CR-02); same key as the updater.
    github_api_url = _cfg('GITHUB_RELEASES_URL') or \
        "https://api.github.com/repos/CteNerd/turbopi-opensource-os/releases/latest"
    
    try:
        # GitHub API requires a User-Agent header
        req = urllib.request.Request(github_api_url)
        req.add_header('User-Agent', 'TurboPi-UpdateChecker/1.0')
        
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            
            # Extract version from tag_name (e.g., "v0.1.0" -> "0.1.0")
            tag_name = data.get('tag_name', '')
            if not tag_name:
                # Missing essential field - return None for consistency
                logging.error("GitHub API response missing 'tag_name' field")
                return None
            
            version = tag_name.lstrip('v')
            
            # Find the release artifact URL (tar.gz file) and checksum
            assets = data.get('assets', [])
            url = None
            checksum = None
            
            for asset in assets:
                # Use defensive programming to handle missing fields
                asset_name = asset.get('name', '')
                if asset_name.endswith('.tar.gz') and not asset_name.endswith('.sha256'):
                    url = asset.get('browser_download_url')
                elif asset_name.endswith('.tar.gz.sha256'):
                    # Found checksum file, download and parse it
                    checksum_url = asset.get('browser_download_url')
                    if checksum_url:
                        try:
                            checksum_req = urllib.request.Request(checksum_url)
                            checksum_req.add_header('User-Agent', 'TurboPi-UpdateChecker/1.0')
                            with urllib.request.urlopen(checksum_req, timeout=10) as checksum_response:
                                checksum_content = checksum_response.read().decode().strip()
                                # Extract checksum (format: "checksum filename" or just "checksum")
                                if checksum_content:
                                    candidate_checksum = checksum_content.split()[0]
                                    # Validate that it's a valid SHA256 checksum (64 hex characters)
                                    if re.fullmatch(r'[a-fA-F0-9]{64}', candidate_checksum):
                                        checksum = candidate_checksum.lower()
                                    else:
                                        logging.warning(
                                            "Checksum file content does not contain a valid SHA256 checksum"
                                        )
                        except Exception as e:
                            logging.warning(f"Failed to fetch checksum file: {e}")
            
            # If no asset found, use tarball_url as fallback
            if not url:
                url = data.get('tarball_url', '')
            
            # Try to extract checksum from release body if not found in assets
            if not checksum:
                body = data.get('body', '')
                # Look for SHA256 checksum patterns in release notes
                # Common formats: "sha256: abc123..." or "SHA256: abc123..."
                checksum_match = re.search(r'(?:sha256|SHA256):\s*([a-fA-F0-9]{64})', body)
                if checksum_match:
                    checksum = checksum_match.group(1).lower()
            
            manifest_url = sig_url = None
            for asset in assets:
                if asset.get('name') == 'manifest.json':
                    manifest_url = asset.get('browser_download_url')
                elif asset.get('name') == 'manifest.json.minisig':
                    sig_url = asset.get('browser_download_url')
            return {
                'version': version,
                'url': url,
                'checksum': checksum,
                'manifest_url': manifest_url,
                'sig_url': sig_url,
            }
    except urllib.error.HTTPError as e:
        logging.error(f"HTTP error fetching latest release: {e.code} {e.reason}")
        return None
    except urllib.error.URLError as e:
        logging.error(f"Network error fetching latest release: {e.reason}")
        return None
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        logging.error(f"Error parsing release data: {e}")
        return None
    except Exception as e:
        logging.error(f"Unexpected error fetching latest release: {e}")
        return None


def trigger_system_update(version: str, url: str, checksum: str,
                          manifest_url: Optional[str] = None, sig_url: Optional[str] = None) -> None:
    """
    Trigger a system update asynchronously via trigger file IPC.
    
    This function creates a trigger file that the updater service polls for.
    The updater service detects the file and initiates the update process.
    
    Args:
        version: Version to install
        url: Download URL
        checksum: SHA256 checksum
    """
    try:
        logging.info(f"Triggering update to version {version}")
        
        # Create a trigger file with update details that the updater service can read
        # Use environment variable for consistency with updater service
        trigger_dir = _cfg('TRIGGER_DIR')
        os.makedirs(trigger_dir, exist_ok=True)
        
        trigger_file = os.path.join(trigger_dir, 'update-trigger.json')
        tmp_trigger_file = trigger_file + '.tmp'
        trigger_data = {
            'version': version,
            'url': url,
            'checksum': checksum,
            'manifest_url': manifest_url,        # signed-release metadata (E5.6); the updater verifies, never trusts it
            'sig_url': sig_url,
            'timestamp': datetime.now(timezone.utc).isoformat()
        }
        
        # Write to a temporary file and atomically rename into place so the updater
        # never observes a partially-written trigger file.
        with open(tmp_trigger_file, 'w') as f:
            json.dump(trigger_data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        
        os.replace(tmp_trigger_file, trigger_file)
        
        logging.info(f"Update trigger file created: {trigger_file}")
        logging.info("Update will be processed by turbopi-updater service")
        
    except Exception as e:
        logging.error(f"Failed to trigger update: {e}")


class APIHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler for the API service"""
    
    # Global wake word engine instance (shared across requests)
    _wake_word_engine: Optional['WakeWordEngine'] = None
    _wake_word_lock = threading.Lock()
    
    # Global command parser instance (shared across requests)
    _command_parser: Optional['CommandIntentParser'] = None
    _command_parser_lock = threading.Lock()

    # Global TTS provider instance (shared across requests)
    _tts_provider: Optional['OpenAITTSProvider'] = None
    _tts_provider_lock = threading.Lock()

    # Global control arbiter for teleoperation
    _control_arbiter: Optional[ControlArbiter] = None

    # E5.4: authentication and authorization. Fail closed: with no AuthService installed every
    # protected route is refused (main() installs one; tests install a stub in src/api/conftest.py).
    _auth: Optional[AuthService] = None

    # MVP 1 camera service relayed to authenticated viewers (None: the in-process, simulated camera HAL).
    _camera_upstream: Optional[CameraUpstream] = None
    _stream_slots = threading.BoundedSemaphore(3)
    RELAY_IO_TIMEOUT_S = 5.0     # every downstream write and upstream read in the relay is bounded by this
    _principal = None
    _control_lock = threading.Lock()

    # Global camera HAL for video streaming
    _camera_hal: Optional[FakeCameraHAL] = None
    _camera_lock = threading.Lock()
    _video_stats_lock = threading.Lock()
    _video_frames_total = 0
    _video_last_frame_ts = 0.0
    _video_fps = 0.0

    # Global follow behavior runtime
    _follow_behavior: Optional[FollowBehavior] = None
    _follow_lock = threading.Lock()
    _follow_thread_started = False
    
    @classmethod
    def get_wake_word_engine(cls):
        """Get or create wake word engine instance (singleton pattern)"""
        if not WAKE_WORD_AVAILABLE:
            return None
        
        with cls._wake_word_lock:
            if cls._wake_word_engine is None:
                # Built from the validated snapshot (S1-2), never from raw os.environ.
                cls._wake_word_engine = WakeWordEngine(WakeWordConfig(
                    wake_word=_cfg('WAKE_WORD'),
                    enabled=bool(_cfg('WAKE_WORD_ENABLED')),
                    case_sensitive=False,
                    timeout_seconds=int(_cfg('WAKE_WORD_TIMEOUT')),
                ))
                logging.info("Wake word engine initialized")
            return cls._wake_word_engine
    
    @classmethod
    def get_command_parser(cls):
        """Get or create command parser instance (singleton pattern)"""
        if not COMMAND_PARSER_AVAILABLE:
            return None
        
        with cls._command_parser_lock:
            if cls._command_parser is None:
                cls._command_parser = CommandIntentParser()
                logging.info("Command intent parser initialized")
            return cls._command_parser

    @classmethod
    def get_tts_provider(cls):
        """Get or create TTS provider instance (singleton pattern)."""
        if not TTS_AVAILABLE:
            return None

        api_key = (_cfg('OPENAI_API_KEY') or '').strip()
        if not api_key:
            return None

        with cls._tts_provider_lock:
            if cls._tts_provider is None:
                cls._tts_provider = OpenAITTSProvider(api_key=api_key)
                logging.info("OpenAI TTS provider initialized")
            return cls._tts_provider

    @classmethod
    def get_control_arbiter(cls):
        """Get or create control arbiter singleton."""
        with cls._control_lock:
            if cls._control_arbiter is None:
                # Last-known-good snapshot: a bad config edit made after startup must not
                # stop STOP/E-STOP from reaching an arbiter (PR #98 review).
                # CR-03: arming is refused while a reload failed or a restart is pending.
                cls._control_arbiter = ControlArbiter(config=active_config(), config_guard=arm_block_reason)
                logging.info("Control arbiter initialized")
            return cls._control_arbiter

    @classmethod
    def get_camera_hal(cls):
        """Get or create camera HAL singleton used by MJPEG stream endpoint."""
        with cls._camera_lock:
            if cls._camera_hal is None:
                # CR-03: backend, device and calibration all come from one active
                # snapshot. HAL_CAMERA_* keys are restart-required, so an edit is never
                # applied by a lazy construction, and an invalid edit cannot block it.
                cfg = active_config()
                calibration = CameraCalibration.from_config(cfg)
                backend = cfg['HAL_CAMERA_BACKEND']
                if backend in ('auto', 'opencv'):
                    try:
                        device_index = int(cfg['HAL_CAMERA_DEVICE'])
                    except ValueError:
                        device_index = -1

                    try:
                        cls._camera_hal = OpenCVCameraHAL(calibration=calibration, device_index=device_index)
                        cls._camera_hal.open()
                        logging.info('Camera HAL initialized using OpenCV backend (device=%s)', device_index)
                    except CameraError as exc:
                        if backend == 'opencv':
                            logging.error('OpenCV camera backend requested but unavailable: %s', exc)
                        else:
                            logging.warning('OpenCV camera backend unavailable, falling back to fake camera: %s', exc)
                        cls._camera_hal = FakeCameraHAL(calibration=calibration)
                        cls._camera_hal.open()
                        logging.info('Camera HAL initialized using fake backend')
                else:
                    cls._camera_hal = FakeCameraHAL(calibration=calibration)
                    cls._camera_hal.open()
                    logging.info('Camera HAL initialized using fake backend')
            elif not cls._camera_hal.is_open():
                cls._camera_hal.open()
            return cls._camera_hal

    @classmethod
    def get_follow_behavior(cls):
        """Get or create follow behavior singleton and runtime loop."""
        with cls._follow_lock:
            if cls._follow_behavior is None:
                cls._follow_behavior = FollowBehavior()
                logging.info("Follow behavior initialized")

            if not cls._follow_thread_started:
                thread = threading.Thread(target=cls._run_follow_loop, daemon=True)
                thread.start()
                cls._follow_thread_started = True
                logging.info("Follow behavior runtime loop started")

            return cls._follow_behavior

    @classmethod
    def _run_follow_loop(cls) -> None:
        """Apply follow behavior autonomy commands on a fixed cadence."""
        while True:
            behavior = cls.get_follow_behavior()
            command = behavior.next_command()
            if command is not None:
                result = cls.get_control_arbiter().apply_autonomy(command)
                if result.get('status') == 'blocked':
                    # Safety states (for example E-Stop) disable follow immediately.
                    behavior.stop()
            time.sleep(0.1)

    @classmethod
    def record_video_frame(cls) -> None:
        """Record frame timing metrics for UI diagnostics."""
        now = time.monotonic()
        with cls._video_stats_lock:
            if cls._video_last_frame_ts > 0:
                delta = now - cls._video_last_frame_ts
                if delta > 0:
                    cls._video_fps = 1.0 / delta
            cls._video_last_frame_ts = now
            cls._video_frames_total += 1

    @classmethod
    def get_video_stats(cls) -> Dict[str, object]:
        """Return current video stream stats for UI FPS display."""
        now = time.monotonic()
        with cls._video_stats_lock:
            active = cls._video_last_frame_ts > 0 and (now - cls._video_last_frame_ts) < 2.0
            return {
                'fps': round(cls._video_fps, 1),
                'frames_total': cls._video_frames_total,
                'active': active,
            }

    def log_message(self, format, *args):
        """Override to log to stdout instead of stderr"""
        sys.stdout.write("%s - [%s] %s\n" %
                        (self.address_string(),
                         self.log_date_time_string(),
                         format % args))

    def _send_json_response(self, status_code: int, payload: Dict, extra_headers: Optional[Dict[str, str]] = None):
        """Send a JSON response with the provided status code."""
        self.send_response(status_code)
        self.send_header('Content-Type', 'application/json')
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def _get_allowed_ui_origin(self) -> Optional[str]:
        """Return the allowed UI origin for this request when present."""
        origin = self.headers.get('Origin')
        if not origin:
            return None

        parsed_origin = urllib.parse.urlparse(origin)
        if parsed_origin.scheme not in ('http', 'https') or not parsed_origin.hostname:
            return None

        request_host = (self.headers.get('Host') or '').split(':', 1)[0].lower()
        if not request_host:
            return None

        ui_port = startup_config()['UI_PORT']  # restart-required; same as the WS guard
        if parsed_origin.port != ui_port:
            return None

        if parsed_origin.hostname.lower() != request_host:
            return None

        return f"{parsed_origin.scheme}://{parsed_origin.netloc}"

    def _require_ui_origin(self) -> bool:
        """Require a same-host UI origin for dangerous system actions."""
        header_value = self.headers.get('Origin') or self.headers.get('Referer')
        if not header_value:
            self._send_json_response(403, {
                'error': 'forbidden',
                'message': 'Requests to this endpoint must originate from the TurboPi UI.'
            })
            return False

        parsed_header = urllib.parse.urlparse(header_value)
        if parsed_header.scheme not in ('http', 'https') or not parsed_header.hostname:
            self._send_json_response(403, {
                'error': 'forbidden',
                'message': 'Requests to this endpoint must originate from the TurboPi UI.'
            })
            return False

        # Same-host UI policy: the Origin/Referer must name this host (as in the
        # Host header) and the UI port. A page on another host that happens to use
        # the UI port must not trigger side effects (PR #99 review).
        request_host = (self.headers.get('Host') or '').split(':', 1)[0].lower()
        ui_port = startup_config()['UI_PORT']  # restart-required; same as the WS guard
        # E5: the unified UI is served by this API, so its own origin (scheme-less netloc equals Host) is trusted too.
        own_origin = parsed_header.netloc.lower() == (self.headers.get('Host') or '').lower()
        if not own_origin and (not request_host or parsed_header.hostname.lower() != request_host
                               or parsed_header.port != ui_port):
            self._send_json_response(403, {
                'error': 'forbidden',
                'message': 'Requests to this endpoint must originate from the TurboPi UI.'
            })
            return False

        return True

    def _run_delayed_command(self, command, timeout: int):
        """Run a system command after the response has been flushed to the client."""
        time.sleep(SYSTEM_ACTION_DELAY_SECONDS)
        try:
            subprocess.run(command, check=False, timeout=timeout)
        except Exception as exc:
            logging.error("Command execution error for %s: %s", command[0], exc)

    def end_headers(self):
        """Add CORS headers to all responses"""
        allowed_origin = self._get_allowed_ui_origin()
        if allowed_origin:
            self.send_header('Access-Control-Allow-Origin', allowed_origin)
            self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        super().end_headers()
    
    def _authorize(self, method: str) -> bool:
        """Default-deny gate for every route (ADR-0006 section 1). Origin checks stay as defence in depth."""
        path = urllib.parse.urlparse(self.path).path
        if self._auth is None:
            from security import policy
            if policy.is_public(method, path):
                return True
            self._send_json_response(503, {'error': 'auth_unavailable', 'message': 'authentication is not configured'})
            return False
        decision = self._auth.decide(method, path, self.headers, self.client_address[0])
        if decision.allowed:
            self._principal, self._decision = decision.principal, decision
            return True
        extra = {'Retry-After': str(int(decision.retry_after) + 1)} if decision.status == 429 else None
        self._send_json_response(decision.status, {'error': decision.code, 'message': decision.message}, extra)
        return False

    def _read_small_json(self, limit: int = 1024) -> Optional[Dict]:
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 <= length <= limit:
                raise ValueError
            body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
            if not isinstance(body, dict):
                raise ValueError
            return body
        except (ValueError, UnicodeDecodeError):
            self._send_json_response(400, {'error': 'bad_request', 'message': 'a small JSON object is required'})
            return None

    def handle_auth(self, method: str, path: str) -> bool:
        """Auth endpoints. Returns True when the request was one of them."""
        auth, source = self._auth, self.client_address[0]
        if (method, path) == ('GET', '/auth/me'):
            p = self._principal
            session = getattr(self._decision, 'session', None)
            self._send_json_response(200, {'client_id': p.client_id, 'name': p.name, 'role': p.role,
                                           'csrf': session.csrf if session else None})
        elif method == 'GET' and path in TELEOP_ASSETS:
            name, ctype = TELEOP_ASSETS[path]
            try:
                with open(os.path.join(TELEOP_DIR, name), 'rb') as fh:
                    data = fh.read()
            except OSError:
                self._send_json_response(404, {'error': 'not_found'})
                return True
            self.send_response(200)
            for k, v in (('Content-Type', ctype), ('Content-Length', str(len(data))), ('Cache-Control', 'no-store'),
                         ('Content-Security-Policy', TELEOP_CSP), ('X-Content-Type-Options', 'nosniff'),
                         ('Referrer-Policy', 'no-referrer'), ('X-Frame-Options', 'DENY')):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        elif (method, path) == ('POST', '/auth/login'):
            body = self._read_small_json()
            if body is None:
                return True
            decision, sid, csrf = auth.login(body.get('token'), source)
            if not decision.allowed:
                self._send_json_response(decision.status, {'error': decision.code, 'message': decision.message})
            else:
                p = decision.principal
                self._send_json_response(200, {'role': p.role, 'client_id': p.client_id, 'csrf': csrf},
                                         {'Set-Cookie': auth.cookie_header(sid, auth.sessions.ttl_s),
                                          'Cache-Control': 'no-store'})
        elif (method, path) == ('POST', '/auth/logout'):
            for part in (self.headers.get('Cookie') or '').split(';'):
                name, _, value = part.strip().partition('=')
                if name == 'jarvis_session':
                    auth.sessions.destroy(value)
            self._send_json_response(200, {'status': 'logged_out'}, {'Set-Cookie': auth.cookie_header('', 0)})
        elif (method, path) == ('POST', '/auth/pair'):
            body = self._read_small_json()
            if body is None:
                return True
            decision, client_id, token = auth.pair(body.get('code'), str(body.get('name') or ''), source)
            if not decision.allowed:
                self._send_json_response(decision.status, {'error': decision.code, 'message': decision.message})
            else:
                self._send_json_response(200, {'client_id': client_id, 'role': 'operator', 'token': token},
                                         {'Cache-Control': 'no-store'})
        elif (method, path) == ('POST', '/ws/ticket'):
            origin, host = self.headers.get('Origin'), self.headers.get('Host')
            if not is_valid_control_ws_origin(origin, host, startup_config()['UI_PORT']) and not self._same_origin(origin, host):
                self._send_json_response(403, {'error': 'forbidden', 'message': 'origin not allowed'})
            else:
                self._send_json_response(200, {'ticket': auth.issue_ticket(self._decision, origin), 'expires_in_s': 30,
                                               'subprotocol': 'jarvis.v1',
                                               'ws_port': startup_config()['API_WS_PORT']}, {'Cache-Control': 'no-store'})
        elif (method, path) == ('POST', '/control/confirm'):
            body = self._read_small_json()
            if body is None:
                return True
            from security import policy
            action = body.get('action')
            if action not in policy.CONFIRM:
                self._send_json_response(400, {'error': 'bad_request', 'message': 'unknown action'})
            else:
                self._send_json_response(200, {'confirm_token': auth.confirms.issue(self._principal, action),
                                               'expires_in_s': 5}, {'Cache-Control': 'no-store'})
        else:
            return False
        return True

    @staticmethod
    def _same_origin(origin: Optional[str], host: Optional[str]) -> bool:
        """The unified UI is served by this API itself: Origin must name exactly this Host."""
        if not origin or not host:
            return False
        parsed = urllib.parse.urlparse(origin)
        return parsed.scheme in ('http', 'https') and parsed.netloc.lower() == host.lower()

    def do_OPTIONS(self):
        """Handle OPTIONS requests for CORS preflight"""
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        """Handle GET requests"""
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._authorize('GET'):
            return
        if self.handle_auth('GET', path):
            return

        if path == '/health':
            self.handle_health()
        elif path == '/control/state':
            self.handle_control_state()
        elif path == '/control/follow/state':
            self.handle_control_follow_state()
        elif path == '/system/version':
            self.handle_system_version()
        elif path == '/updates/check':
            self.handle_updates_check()
        elif path == '/updates/config':
            self.handle_updates_config_get()
        elif path == '/video/stream':
            self.handle_video_stream(parsed.query)
        elif path == '/video/source':
            self.handle_video_source()
        elif path == '/video/stats':
            self.handle_video_stats()
        elif path == '/diagnostics/bundle':
            self.handle_diagnostics_bundle()
        elif path == '/voice/wake-word/status':
            self.handle_wake_word_status()
        elif path == '/voice/wake-word/config':
            self.handle_wake_word_get_config()
        else:
            self.send_error(404, "Not Found")
    
    def do_POST(self):
        """Handle POST requests"""
        if not self._authorize('POST'):
            return
        if self.handle_auth('POST', urllib.parse.urlparse(self.path).path):
            return
        if self.path == '/updates/apply':
            self.handle_updates_apply()
        elif self.path == '/updates/config':
            self.handle_updates_config_update()
        elif self.path == '/control/arm':
            self.handle_control_arm()
        elif self.path == '/control/disarm':
            self.handle_control_disarm()
        elif self.path == '/control/estop':
            self.handle_control_estop()
        elif self.path == '/control/estop/reset':
            self.handle_control_estop_reset()
        elif self.path == '/control/battery/clear':
            self.handle_control_battery_clear()
        elif self.path == '/control/head':
            self.handle_control_head()
        elif self.path == '/control/follow/start':
            self.handle_control_follow_start()
        elif self.path == '/control/follow/stop':
            self.handle_control_follow_stop()
        elif self.path == '/control/follow/observation':
            self.handle_control_follow_observation()
        elif self.path == '/system/restart':
            self.handle_system_restart()
        elif self.path == '/system/reboot':
            self.handle_system_reboot()
        elif self.path == '/voice/wake-word/config':
            self.handle_wake_word_update_config()
        elif self.path == '/voice/stt':
            self.handle_stt()
        elif self.path == '/voice/command':
            self.handle_voice_command()
        elif self.path == '/voice/tts':
            self.handle_voice_tts()
        elif self.path == '/voice/conversation':
            self.handle_voice_conversation()
        else:
            self.send_error(404, "Not Found")

    def handle_health(self):
        """Handle /health endpoint"""
        try:
            health_data = build_health_snapshot()

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(health_data).encode())
        except Exception as e:
            # Log the detailed error internally
            logging.error(f"Health endpoint error: {str(e)}")
            # Return generic error message to client
            self.send_error(500, "Internal Server Error: Unable to retrieve health status")

    def handle_diagnostics_bundle(self):
        """Handle GET /diagnostics/bundle endpoint."""
        try:
            if not self._require_ui_origin():
                return
            payload = build_diagnostics_bundle()
            timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            filename = f'turbopi-diagnostics-{timestamp}.tar.gz'
            self.send_response(200)
            self.send_header('Content-Type', 'application/gzip')
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(payload)
        except Exception as exc:
            logging.error('Failed to build diagnostics bundle: %s', exc)
            self._send_json_response(500, {
                'error': 'internal_server_error',
                'message': 'Unable to generate diagnostics bundle',
            })

    def handle_system_version(self):
        """Handle /system/version endpoint"""
        try:
            current_version = get_current_version()
            
            # Try to fetch latest stable release
            latest_release = fetch_latest_stable_release()
            latest_stable = latest_release['version'] if latest_release else None
            
            version_data = {
                'current': current_version,
                'latest_stable': latest_stable
            }
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(version_data).encode())
            
        except Exception as e:
            logging.error(f"System version endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to retrieve version information")

    def handle_system_restart(self):
        """Handle POST /system/restart — restart all TurboPi systemd services."""
        if not self._require_ui_origin():
            return

        self.send_response(202)
        self.end_headers()
        logging.info("Service restart requested via API")

        t = threading.Thread(
            target=self._run_delayed_command,
            args=(
                ['systemctl', 'try-restart',
                 'turbopi-api', 'turbopi-ui', 'turbopi-updater',
                 'turbopi-wake-word'],
                30,
            ),
            daemon=True,
        )
        t.start()

    def handle_system_reboot(self):
        """Handle POST /system/reboot — reboot the Raspberry Pi."""
        if not self._require_ui_origin():
            return

        self.send_response(202)
        self.end_headers()
        logging.info("System reboot requested via API")

        t = threading.Thread(
            target=self._run_delayed_command,
            args=(['reboot'], 10),
            daemon=True,
        )
        t.start()

    def handle_updates_check(self):
        """Handle /updates/check endpoint"""
        try:
            current_version = get_current_version()
            
            # Fetch latest stable release
            latest_release = fetch_latest_stable_release()
            
            if latest_release:
                latest_version = latest_release['version']
                update_available = is_newer_version(current_version, latest_version)
            else:
                # If we can't fetch the latest release, return unavailable
                latest_version = None
                update_available = False
            
            updates_data = {
                'update_available': update_available,
                'latest_version': latest_version
            }
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(updates_data).encode())
            
        except Exception as e:
            logging.error(f"Updates check endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to check for updates")

    def handle_updates_config_get(self):
        """Handle GET /updates/config endpoint."""
        self._send_json_response(200, get_update_config())

    def handle_updates_config_update(self):
        """Handle POST /updates/config endpoint."""
        try:
            if not self._require_ui_origin():
                return

            content_length_header = self.headers.get('Content-Length')
            if content_length_header is None:
                content_length = 0
            else:
                try:
                    content_length = int(content_length_header)
                except (TypeError, ValueError):
                    self._send_json_response(400, {
                        'error': 'bad_request',
                        'message': 'Invalid Content-Length header: must be an integer',
                    })
                    return

            if content_length <= 0:
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'Request body is required',
                })
                return

            if content_length > _MAX_UPDATE_CONFIG_BODY_BYTES:
                self._send_json_response(413, {
                    'error': 'payload_too_large',
                    'message': f'Request body exceeds {_MAX_UPDATE_CONFIG_BODY_BYTES} bytes',
                })
                return

            try:
                payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
            except json.JSONDecodeError:
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'Invalid JSON in request body',
                })
                return

            if not isinstance(payload, dict):
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'Request body must be a JSON object',
                })
                return

            if not any(key in payload for key in ('auto_update', 'channel', 'schedule_utc')):
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'At least one of auto_update, channel, or schedule_utc is required',
                })
                return

            auto_update_value = None
            if 'auto_update' in payload:
                if not isinstance(payload['auto_update'], bool):
                    self._send_json_response(400, {
                        'error': 'bad_request',
                        'message': 'auto_update must be a boolean',
                    })
                    return
                auto_update_value = payload['auto_update']

            channel_value = None
            if 'channel' in payload:
                channel = str(payload['channel']).strip().lower()
                if channel != 'stable':
                    self._send_json_response(400, {
                        'error': 'bad_request',
                        'message': 'Only stable channel is allowed',
                    })
                    return
                channel_value = channel

            schedule_value = None
            if 'schedule_utc' in payload:
                schedule = str(payload['schedule_utc']).strip()
                if not _SCHEDULE_HHMM_RE.match(schedule):
                    self._send_json_response(400, {
                        'error': 'bad_request',
                        'message': 'schedule_utc must be in HH:MM 24-hour format (UTC)',
                    })
                    return
                schedule_value = schedule

            if config_file_mode():
                # The active source is JARVIS_CONFIG_FILE: env writes would be ignored and a
                # second file would diverge. Edit and validate that file instead (S1-2).
                self._send_json_response(409, {
                    'error': 'config_file_managed',
                    'message': 'Configuration is managed by JARVIS_CONFIG_FILE; '
                               'edit it and run python -m config.check',
                })
                return

            env_updates = {}
            if auto_update_value is not None:
                env_updates['AUTO_UPDATE'] = 'true' if auto_update_value else 'false'
            if channel_value is not None:
                env_updates['AUTO_UPDATE_CHANNEL'] = channel_value
            if schedule_value is not None:
                env_updates['AUTO_UPDATE_SCHEDULE_UTC'] = schedule_value
            previous = {k: os.environ.get(k) for k in env_updates}
            os.environ.update(env_updates)
            try:
                get_config()  # the candidate runtime config must validate before it is applied
            except ConfigError as exc:
                for k, v in previous.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                self._send_json_response(400, {
                    'error': 'invalid_config',
                    'message': f'Rejected: {exc}',
                })
                return

            persisted = persist_update_config(
                auto_update=auto_update_value,
                channel=channel_value,
                schedule_utc=schedule_value,
            )
            response = get_update_config()
            response['persisted'] = persisted
            if not persisted:
                logging.warning(
                    'Update config applied for current runtime but failed to persist; '
                    'settings will not survive reboot'
                )
                response['error'] = 'persistence_failed'
                response['message'] = (
                    'Settings were applied for the current runtime, but failed to persist '
                    'and will not survive reboot'
                )
                self._send_json_response(500, response)
                return

            self._send_json_response(200, response)
        except Exception:
            logging.exception('Unexpected error while updating update configuration')
            self._send_json_response(500, {
                'error': 'internal_server_error',
                'message': 'Failed to update update configuration',
            })

    def handle_control_arm(self):
        """Handle POST /control/arm endpoint."""
        if not self._require_ui_origin():
            return
        arbiter = self.get_control_arbiter()
        result = arbiter.arm()
        status_code = 200 if result.get('status') == 'armed' else 409
        self._send_json_response(status_code, result)

    def handle_control_disarm(self):
        """Handle POST /control/disarm endpoint."""
        if not self._require_ui_origin():
            return
        self.get_follow_behavior().stop()
        arbiter = self.get_control_arbiter()
        self._send_json_response(200, arbiter.disarm())

    def handle_control_estop(self):
        """Handle POST /control/estop endpoint."""
        if not self._require_ui_origin():
            return
        self.get_follow_behavior().stop()
        arbiter = self.get_control_arbiter()
        self._send_json_response(200, arbiter.engage_estop())

    def handle_control_estop_reset(self):
        """Handle POST /control/estop/reset endpoint."""
        if not self._require_ui_origin():
            return
        arbiter = self.get_control_arbiter()
        self._send_json_response(200, arbiter.clear_estop())

    def handle_control_battery_clear(self):
        """Handle POST /control/battery/clear: operator clear of a latched battery fault."""
        if not self._require_ui_origin():
            return
        result = self.get_control_arbiter().clear_battery_fault()
        self._send_json_response(200 if result.get('status') == 'cleared' else 409, result)

    def handle_control_state(self):
        """Handle GET /control/state endpoint."""
        arbiter = self.get_control_arbiter()
        self._send_json_response(200, arbiter.get_state().to_dict())

    def handle_control_head(self):
        """Handle POST /control/head endpoint."""
        if not self._require_ui_origin():
            return

        content_length_header = self.headers.get('Content-Length')
        if content_length_header is None:
            content_length = 0
        else:
            try:
                content_length = int(content_length_header)
            except (TypeError, ValueError):
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'Invalid Content-Length header: must be an integer',
                })
                return

        if content_length <= 0:
            self._send_json_response(400, {
                'error': 'bad_request',
                'message': 'Request body is required.',
            })
            return

        if content_length > _MAX_HEAD_BODY_BYTES:
            self._send_json_response(413, {
                'error': 'payload_too_large',
                'message': f'Request body exceeds {_MAX_HEAD_BODY_BYTES} bytes',
            })
            return

        try:
            payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('payload_must_be_object')

            center = bool(payload.get('center', False))
            arbiter = self.get_control_arbiter()
            if center:
                result = arbiter.center_head()
            else:
                pan_deg = float(payload['pan_deg'])
                tilt_deg = float(payload['tilt_deg'])
                result = arbiter.apply_head(pan_deg, tilt_deg)
        except (KeyError, ValueError, TypeError, json.JSONDecodeError):
            self._send_json_response(400, {
                'error': 'bad_request',
                'message': 'Payload must include pan_deg and tilt_deg numbers, or center=true.',
            })
            return

        status = result.get('status')
        if status == 'ok':
            self._send_json_response(200, result)
            return

        if status == 'blocked':
            self._send_json_response(409, result)
            return

        self._send_json_response(500, result)

    def handle_control_follow_state(self):
        """Handle GET /control/follow/state endpoint."""
        follow = self.get_follow_behavior()
        self._send_json_response(200, follow.state())

    def handle_control_follow_start(self):
        """Handle POST /control/follow/start endpoint."""
        if not self._require_ui_origin():
            return

        target_id = None
        content_length = int(self.headers.get('Content-Length', 0))
        if content_length > 0:
            try:
                body = self.rfile.read(content_length).decode('utf-8')
                payload = json.loads(body)
                if 'target_id' in payload and payload['target_id'] is not None:
                    target_id = int(payload['target_id'])
                    if target_id < 1:
                        raise ValueError('target_id must be >= 1')
            except (json.JSONDecodeError, ValueError, TypeError):
                self._send_json_response(400, {
                    'error': 'bad_request',
                    'message': 'Invalid follow start payload. Optional target_id must be a positive integer.',
                })
                return

        follow = self.get_follow_behavior()
        self._send_json_response(200, follow.start(target_id=target_id))

    def handle_control_follow_stop(self):
        """Handle POST /control/follow/stop endpoint."""
        if not self._require_ui_origin():
            return

        follow = self.get_follow_behavior()
        follow.stop()
        self.get_control_arbiter().stop()
        self._send_json_response(200, {'status': 'stopped'})

    def handle_control_follow_observation(self):
        """Handle POST /control/follow/observation endpoint."""
        if not self._require_ui_origin():
            return

        content_length = int(self.headers.get('Content-Length', 0))
        if content_length <= 0:
            self._send_json_response(400, {
                'error': 'bad_request',
                'message': 'Request body is required.',
            })
            return

        try:
            payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
            target_id = int(payload['target_id'])
            center_x = float(payload['center_x'])
            area = float(payload['area'])
            if target_id < 1:
                raise ValueError('target_id must be >= 1')
            if not (0.0 <= center_x <= 1.0):
                raise ValueError('center_x must be in [0.0, 1.0]')
            if not (0.0 <= area <= 1.0):
                raise ValueError('area must be in [0.0, 1.0]')
        except (KeyError, ValueError, TypeError, json.JSONDecodeError):
            self._send_json_response(400, {
                'error': 'bad_request',
                'message': 'Payload must include target_id (int), center_x [0..1], area [0..1].',
            })
            return

        follow = self.get_follow_behavior()
        accepted = follow.update_observation(
            TargetObservation(
                target_id=target_id,
                center_x=center_x,
                area=area,
                timestamp=time.monotonic(),
            )
        )
        self._send_json_response(200, {'status': 'accepted' if accepted else 'ignored'})

    def handle_video_source(self):
        """GET /video/source: what the pictures are. ``source`` is ``camera`` (real), ``sim`` or ``unknown``;
        ``available`` is false whenever no fresh frame can be shown. Independent of motion/telemetry provenance."""
        up = self._camera_upstream
        if up is not None:
            payload = up.status()
        else:
            cam = self.get_camera_hal()
            payload = {'source': 'sim' if isinstance(cam, FakeCameraHAL) else 'camera', 'available': True,
                       'fps': float(cam.calibration.fps), 'error': ''}
        self._send_json_response(200, dict(payload, via='camera-service' if up is not None else 'in-process'),
                                 {'Cache-Control': 'no-store'})

    def _proxy_video_stream(self, query: str):
        """Relay the MVP 1 camera service's MJPEG to this authenticated viewer (token stays server-side)."""
        params = urllib.parse.parse_qs(query)
        try:
            frames = max(min(int(params.get('frames', ['0'])[0]), 10000), 0)
            seconds = max(min(float(params.get('seconds', [str(DEFAULT_VIDEO_STREAM_SECONDS)])[0]), 3600.0), 0.1)
        except ValueError:
            frames, seconds = 0, DEFAULT_VIDEO_STREAM_SECONDS
        if not self._stream_slots.acquire(blocking=False):
            self._send_json_response(503, {'error': 'too_many_viewers'}, {'Retry-After': '5'})
            return
        conn = None
        try:
            try:
                self.connection.settimeout(self.RELAY_IO_TIMEOUT_S)   # a viewer that stops reading cannot pin a slot (any transport)
                conn, resp, ctype = self._camera_upstream.open_stream(frames)
            except UpstreamError as exc:
                logging.warning('camera upstream: %s', exc)
                self._send_json_response(502, {'error': 'camera_unavailable', 'message': 'camera service unavailable'})
                return
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.end_headers()
            if conn.sock is not None:
                conn.sock.settimeout(self.RELAY_IO_TIMEOUT_S)         # upstream stall ends the relay
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                chunk = resp.read1(16384)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            logging.info('Video relay ended')
        finally:
            if conn is not None:
                conn.close()
            self._stream_slots.release()

    def handle_video_stream(self, query: str):
        """Handle GET /video/stream endpoint with multipart MJPEG output."""
        if self._camera_upstream is not None:
            return self._proxy_video_stream(query)
        camera = self.get_camera_hal()
        max_frames = 0
        max_seconds = DEFAULT_VIDEO_STREAM_SECONDS
        query_params = urllib.parse.parse_qs(query)
        if 'frames' in query_params:
            try:
                max_frames = max(int(query_params['frames'][0]), 0)
            except (ValueError, TypeError):
                max_frames = 0
        if 'seconds' in query_params:
            try:
                max_seconds = max(float(query_params['seconds'][0]), 0.1)
            except (ValueError, TypeError):
                max_seconds = DEFAULT_VIDEO_STREAM_SECONDS

        try:
            calibration = camera.calibration
            frame_interval_s = 1.0 / max(calibration.fps, 1)
            stream_started_at = time.monotonic()

            self.send_response(200)
            self.send_header('Content-Type', f'multipart/x-mixed-replace; boundary={MJPEG_BOUNDARY}')
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.end_headers()

            sent_frames = 0
            while True:
                try:
                    frame = camera.get_frame()
                except CameraError:
                    # Re-open once if the camera was closed by a service restart race.
                    camera.open()
                    frame = camera.get_frame()

                # Use native JPEG payload when available; otherwise emit deterministic fallback JPEG.
                frame_data = frame.data
                if frame_data.startswith(b'\xff\xd8') and frame_data.endswith(b'\xff\xd9'):
                    jpeg_data = frame_data
                else:
                    jpeg_data = FALLBACK_JPEG_BYTES
                payload = (
                    f'--{MJPEG_BOUNDARY}\r\n'
                    'Content-Type: image/jpeg\r\n'
                    f'Content-Length: {len(jpeg_data)}\r\n\r\n'
                ).encode('ascii') + jpeg_data + b'\r\n'

                self.wfile.write(payload)
                self.wfile.flush()
                self.record_video_frame()
                sent_frames += 1
                if max_frames and sent_frames >= max_frames:
                    break
                if (time.monotonic() - stream_started_at) >= max_seconds:
                    break
                time.sleep(frame_interval_s)
        except (BrokenPipeError, ConnectionResetError):
            logging.info('Video stream client disconnected')
        except Exception as exc:
            logging.error('Video stream error: %s', exc)

    def handle_video_stats(self):
        """Handle GET /video/stats endpoint."""
        self._send_json_response(200, self.get_video_stats())
    
    def handle_updates_apply(self):
        """Handle /updates/apply endpoint"""
        try:
            if not self._require_ui_origin():
                return

            current_version = get_current_version()
            
            # Fetch latest stable release with checksum
            latest_release = fetch_latest_stable_release()
            
            if not latest_release:
                self.send_error(500, "Failed to fetch latest release information")
                return
            
            latest_version = latest_release['version']
            download_url = latest_release['url']
            checksum = latest_release.get('checksum')
            
            # Validate we have all required information
            if not download_url:
                self.send_error(500, "No download URL available for latest release")
                return
            
            if not checksum:
                self.send_error(500, "No checksum available for latest release - cannot verify integrity")
                return

            manifest_url = latest_release.get('manifest_url')
            sig_url = latest_release.get('sig_url')
            if _signing_required() and not (manifest_url and sig_url):
                # The updater refuses unsigned releases (E5.6): say so now instead of accepting a trigger that cannot succeed.
                self.send_error(409, "Latest release has no signed manifest; signed updates are required")
                return
            
            # Check if update is needed
            if not is_newer_version(current_version, latest_version):
                response_data = {
                    'status': 'no_update_needed',
                    'message': f'Already running latest version {current_version}'
                }
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(response_data).encode())
                return
            
            # Trigger update asynchronously
            logging.info(f"Starting update from {current_version} to {latest_version}")
            
            # Start update in background thread
            update_thread = threading.Thread(
                target=trigger_system_update,
                args=(latest_version, download_url, checksum, manifest_url, sig_url),
                daemon=True
            )
            update_thread.start()
            
            # Return 202 Accepted immediately
            response_data = {
                'status': 'update_started',
                'message': f'Update to version {latest_version} has been initiated',
                'version': latest_version
            }
            
            self.send_response(202)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(response_data).encode())
            
            logging.info(f"Update request accepted for version {latest_version}")
            
        except Exception as e:
            logging.error(f"Updates apply endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to apply update")
    
    def handle_wake_word_status(self):
        """Handle GET /voice/wake-word/status endpoint"""
        try:
            engine = self.get_wake_word_engine()
            if engine is None:
                self.send_error(503, "Wake word engine not available")
                return
            
            status = engine.get_status()
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(status).encode())
            
        except Exception as e:
            logging.error(f"Wake word status endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to get wake word status")
    
    def handle_wake_word_get_config(self):
        """Handle GET /voice/wake-word/config endpoint"""
        try:
            engine = self.get_wake_word_engine()
            if engine is None:
                self.send_error(503, "Wake word engine not available")
                return
            
            config = engine.get_config()
            config_data = {
                'wake_word': config.wake_word,
                'enabled': config.enabled,
                'timeout_seconds': config.timeout_seconds
            }
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(config_data).encode())
            
        except Exception as e:
            logging.error(f"Wake word config get endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to get wake word configuration")
    
    def handle_wake_word_update_config(self):
        """Handle POST /voice/wake-word/config endpoint"""
        try:
            engine = self.get_wake_word_engine()
            if engine is None:
                self.send_error(503, "Wake word engine not available")
                return
            
            # Read request body
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_error(400, "Request body is required")
                return
            
            body = self.rfile.read(content_length).decode('utf-8')
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self.send_error(400, "Invalid JSON in request body")
                return
            
            # Extract configuration parameters
            wake_word = data.get('wake_word')
            enabled = data.get('enabled')
            
            # Validate at least one parameter is provided
            if wake_word is None and enabled is None:
                self.send_error(400, "At least one of 'wake_word' or 'enabled' must be provided")
                return
            
            if config_file_mode():
                # Same contract as /updates/config: never change runtime state or write an
                # unrelated file when JARVIS_CONFIG_FILE is the authoritative source.
                self._send_json_response(409, {
                    'error': 'config_file_managed',
                    'message': 'Configuration is managed by JARVIS_CONFIG_FILE; '
                               'edit it and run python -m config.check',
                })
                return

            # Update configuration
            try:
                engine.update_config(wake_word=wake_word, enabled=enabled)
            except ValueError as ve:
                self.send_error(400, f"Invalid configuration: {str(ve)}")
                return
            
            # Return updated configuration
            config = engine.get_config()
            persisted = persist_wake_word_config(config.wake_word, config.enabled)
            if not persisted:
                logging.warning('Wake word configuration updated in runtime but failed to persist to config.env')

            response_data = {
                'status': 'updated',
                'wake_word': config.wake_word,
                'enabled': config.enabled,
                'timeout_seconds': config.timeout_seconds,
                'persisted': persisted,
            }
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(response_data).encode())
            
            logging.info(f"Wake word configuration updated: wake_word={config.wake_word}, enabled={config.enabled}")
            
        except Exception as e:
            logging.error(f"Wake word config update endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to update wake word configuration")
    
    def handle_stt(self):
        """Handle POST /voice/stt endpoint"""
        try:
            # Check if OpenAI API key is configured
            openai_api_key = _cfg('OPENAI_API_KEY') or None
            if not openai_api_key:
                logging.error("STT request failed: OPENAI_API_KEY not configured")
                self.send_error(500, "STT service not configured: Missing OPENAI_API_KEY")
                return
            
            # Validate Content-Type
            content_type = self.headers.get('Content-Type', '')
            if not content_type.startswith('audio/wav'):
                self.send_error(400, "Invalid Content-Type: Expected audio/wav")
                return
            
            # Read and validate Content-Length header
            content_length_header = self.headers.get('Content-Length')
            if content_length_header is None:
                content_length = 0
            else:
                try:
                    content_length = int(content_length_header)
                except (TypeError, ValueError):
                    self.send_error(400, "Invalid Content-Length header: must be an integer")
                    return
            
            if content_length < 0:
                self.send_error(400, "Invalid Content-Length header: must be non-negative")
                return
            
            if content_length == 0:
                self.send_error(400, "No audio data provided")
                return
            
            # Limit audio size to prevent memory issues (10MB max)
            max_size = 10 * 1024 * 1024  # 10MB
            if content_length > max_size:
                self.send_error(413, f"Audio file too large: Maximum size is {max_size} bytes")
                return
            
            audio_data = self.rfile.read(content_length)
            
            # Call OpenAI Whisper API
            try:
                # Prepare multipart/form-data request per RFC 2046
                boundary = '----WebKitFormBoundary7MA4YWxkTrZu0gW'
                boundary_bytes = boundary.encode('ascii')
                
                # Build multipart body with correct CRLF placement:
                # --boundary\r\n
                # Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n
                # Content-Type: audio/wav\r\n
                # \r\n
                # <audio_data>\r\n
                # --boundary\r\n
                # Content-Disposition: form-data; name="model"\r\n
                # \r\n
                # whisper-1\r\n
                # --boundary--\r\n
                body = (
                    b"--" + boundary_bytes + b"\r\n"
                    b'Content-Disposition: form-data; name="file"; filename="audio.wav"' + b"\r\n"
                    b"Content-Type: audio/wav" + b"\r\n"
                    b"\r\n"
                    + audio_data + b"\r\n"
                    + b"--" + boundary_bytes + b"\r\n"
                    + b'Content-Disposition: form-data; name="model"' + b"\r\n"
                    + b"\r\n"
                    + b"whisper-1" + b"\r\n"
                    + b"--" + boundary_bytes + b"--" + b"\r\n"
                )
                
                # Create request to OpenAI API
                openai_url = 'https://api.openai.com/v1/audio/transcriptions'
                req = urllib.request.Request(openai_url, data=body, method='POST')
                req.add_header('Authorization', f'Bearer {openai_api_key}')
                req.add_header('Content-Type', f'multipart/form-data; boundary={boundary}')
                
                # Make API call
                with urllib.request.urlopen(req, timeout=30) as response:
                    response_data = json.loads(response.read().decode())
                    transcript = response_data.get('text', '')
                    
                    # Return transcript
                    result = {
                        'transcript': transcript
                    }
                    
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(result).encode())
                    
                    logging.info(f"STT completed successfully: {len(audio_data)} bytes -> {len(transcript)} chars")
                    
            except urllib.error.HTTPError as e:
                # Don't log error body as it may contain sensitive information
                logging.error(f"OpenAI API error: HTTP {e.code}")
                
                if e.code == 401:
                    self.send_error(500, "STT service authentication failed: Invalid API key")
                elif e.code == 429:
                    self.send_error(503, "STT service rate limit exceeded: Please try again later")
                else:
                    self.send_error(500, f"STT service error: OpenAI API returned {e.code}")
                    
            except urllib.error.URLError as e:
                logging.error(f"Network error calling OpenAI API: {e.reason}")
                self.send_error(503, "STT service unavailable: Network error")
                
            except json.JSONDecodeError as e:
                logging.error(f"Failed to parse OpenAI API response: {e}")
                self.send_error(500, "STT service error: Invalid response from OpenAI API")
                
        except Exception as e:
            logging.error(f"STT endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to process STT request")
    
    def handle_voice_command(self):
        """
        Handle POST /voice/command endpoint
        
        Parses a voice transcript into a command intent that will be routed
        through the safety arbiter. This endpoint does NOT execute commands.
        """
        try:
            parser = self.get_command_parser()
            if parser is None:
                self.send_error(503, "Command parser not available")
                return
            
            # Read request body
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_error(400, "Request body is required")
                return
            
            body = self.rfile.read(content_length).decode('utf-8')
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self.send_error(400, "Invalid JSON in request body")
                return
            
            # Extract transcript
            transcript = data.get('transcript')
            if not transcript:
                self.send_error(400, "Missing required field: transcript")
                return
            
            # Parse command intent
            intent = parser.parse(transcript)
            
            # Log the parsed intent for audit trail
            logging.info(
                f"Voice command parsed: command={intent.command.value}, "
                f"target={intent.target}, valid={intent.is_valid()}, "
                f"confidence={intent.confidence}"
            )
            
            # Return intent (does NOT execute - routing to arbiter is external)
            result = intent.to_dict()
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
            
        except Exception as e:
            logging.error(f"Voice command endpoint error: {str(e)}")
            self.send_error(500, "Internal Server Error: Unable to parse voice command")

    def handle_voice_tts(self):
        """Handle POST /voice/tts endpoint."""
        try:
            if not self._require_ui_origin():
                return

            provider = self.get_tts_provider()
            if provider is None:
                self.send_error(503, "TTS service not configured")
                return

            content_length_header = self.headers.get('Content-Length')
            if content_length_header is None:
                content_length = 0
            else:
                try:
                    content_length = int(content_length_header)
                except (TypeError, ValueError):
                    self.send_error(400, "Invalid Content-Length header: must be an integer")
                    return

            if content_length <= 0:
                self.send_error(400, "Request body is required")
                return
            if content_length > (16 * 1024):
                self.send_error(413, "TTS request too large")
                return

            body = self.rfile.read(content_length).decode('utf-8')
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                self.send_error(400, "Invalid JSON in request body")
                return

            text = str(payload.get('text', '')).strip()
            if not text:
                self.send_error(400, "Missing required field: text")
                return
            if len(text) > 1000:
                self.send_error(400, "Text is too long (max 1000 characters)")
                return

            voice = str(payload.get('voice', 'alloy')).strip() or 'alloy'

            try:
                audio_bytes = provider.synthesize(text, voice=voice)
            except TTSError as exc:
                logging.error("TTS synthesis error: %s", exc)
                self.send_error(503, "TTS provider temporarily unavailable")
                return
            except Exception as exc:
                logging.exception("Unexpected TTS provider error: %s", exc)
                self.send_error(503, "TTS provider temporarily unavailable")
                return

            self.send_response(200)
            self.send_header('Content-Type', 'audio/mpeg')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(audio_bytes)))
            self.end_headers()
            self.wfile.write(audio_bytes)
        except Exception as exc:
            logging.error("TTS endpoint error: %s", exc)
            self.send_error(500, "Internal Server Error: Unable to synthesize speech")

    def handle_voice_conversation(self):
        """Handle POST /voice/conversation endpoint.

        This endpoint is intentionally isolated from control execution. It can
        produce conversational replies only.
        """
        try:
            if not self._require_ui_origin():
                return

            content_length_header = self.headers.get('Content-Length')
            if content_length_header is None:
                content_length = 0
            else:
                try:
                    content_length = int(content_length_header)
                except (TypeError, ValueError):
                    self.send_error(400, "Invalid Content-Length header: must be an integer")
                    return

            if content_length <= 0:
                self.send_error(400, "Request body is required")
                return
            if content_length > (16 * 1024):
                self.send_error(413, "Conversation request too large")
                return

            try:
                payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
            except json.JSONDecodeError:
                self.send_error(400, "Invalid JSON in request body")
                return

            message = str(payload.get('message', '')).strip()
            if not message:
                self.send_error(400, "Missing required field: message")
                return
            if len(message) > 1000:
                self.send_error(400, "Message is too long (max 1000 characters)")
                return

            parser = self.get_command_parser()
            if conversation_guardrail_triggered(message, parser):
                self._send_json_response(200, {
                    'reply': (
                        'I cannot process control commands in conversation mode. '
                        'Use the dedicated control UI or voice command endpoint.'
                    ),
                    'guardrail_triggered': True,
                })
                return

            reply = generate_conversation_reply(message)
            self._send_json_response(200, {
                'reply': reply,
                'guardrail_triggered': False,
            })
        except Exception as exc:
            logging.error('Conversation endpoint error: %s', exc)
            self.send_error(500, 'Internal Server Error: Unable to process conversation request')


def stop_on_exit(arbiter) -> None:
    """Terminal stop (S1-4): latch SHUTDOWN, zero all motion and disarm.

    Runs at interpreter exit and on SIGTERM/SIGINT. After it, the arbiter rejects
    every arm and motion command, so a request still being served cannot restart
    output."""
    try:
        arbiter.shutdown()
        logging.info('Shutdown: motion zeroed and control disarmed')
    except Exception:  # pragma: no cover - last-resort path
        logging.exception('Shutdown stop failed')


def install_stop_on_exit(arbiter) -> None:
    """Register the stop-on-exit hook for normal exit and termination signals."""
    import atexit
    import signal

    atexit.register(stop_on_exit, arbiter)

    def _on_signal(signum, _frame):
        stop_on_exit(arbiter)
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _on_signal)


WS_SUBPROTOCOL = 'jarvis.v1'
TELEOP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ui', 'teleop')
TELEOP_ASSETS = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/teleop.js': ('teleop.js', 'application/javascript; charset=utf-8'),
    '/teleop_logic.js': ('teleop_logic.js', 'application/javascript; charset=utf-8'),
    '/teleop.css': ('teleop.css', 'text/css; charset=utf-8'),
}
# Static, secret-free assets; every data call the page makes is authenticated (E5.4).
TELEOP_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
              "connect-src 'self' ws: wss:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
REVOCATION_POLL_S = 0.5


def _ws_ticket_from(headers) -> Optional[str]:
    """The ticket travels as a ``ticket.<value>`` Sec-WebSocket-Protocol entry, never in the URL."""
    for part in (headers.get('Sec-WebSocket-Protocol') or '').split(','):
        part = part.strip()
        if part.startswith('ticket.'):
            return part[len('ticket.'):]
    return None


def build_ws_handler(bridge, ui_port: int, auth: Optional[AuthService] = None, allow_unauthenticated: bool = False):
    """WebSocket control handler (shared by main() and the S1-4 concurrency tests).

    Fail closed: without an AuthService the handler refuses every connection unless a test explicitly
    passes ``allow_unauthenticated=True``. With auth: ticket handshake, per-message re-validation,
    strict schema, strictly increasing ``seq``, drive rate limit, revocation closes within ~0.5 s.
    A close while controlling means STOP then DISARMED (bridge.disconnect)."""

    async def ws_handler(websocket, path=None):
        path = path if path is not None else getattr(websocket, 'path', None)
        if path != '/ws/control':
            await websocket.close(code=1008, reason='Invalid path')
            return

        origin = websocket.request_headers.get('Origin')
        host_header = websocket.request_headers.get('Host')
        principal = None
        if auth is not None:
            host = (host_header or '').rsplit(':', 1)[0].lower().strip('[]')
            parsed = urllib.parse.urlparse(origin or '')
            if not origin or (parsed.hostname or '').lower() != host:
                await websocket.close(code=1008, reason='Forbidden origin')
                return
            ticket = _ws_ticket_from(websocket.request_headers)
            principal = auth.redeem_ticket(ticket, origin) if ticket else None
            if principal is None or not principal.allows('operator'):
                await websocket.close(code=1008, reason='Unauthorized')
                return
        elif not allow_unauthenticated:
            await websocket.close(code=1008, reason='Authentication not configured')
            return
        elif not is_valid_control_ws_origin(origin, host_header, ui_port):
            await websocket.close(code=1008, reason='Forbidden origin')
            return

        connection_id = id(websocket)
        bridge.connect(connection_id)
        guard = MessageGuard() if auth is not None else None

        async def watch_revocation():
            while True:
                await asyncio.sleep(REVOCATION_POLL_S)
                if not auth.principal_active(principal.client_id):
                    await websocket.close(code=1008, reason='Revoked')
                    return

        watcher = asyncio.ensure_future(watch_revocation()) if auth is not None else None
        try:
            async for message in websocket:
                if auth is not None:
                    if not auth.principal_active(principal.client_id):      # ongoing validation, every message
                        await websocket.close(code=1008, reason='Revoked')
                        break
                    forward, reply = guard.check(message)
                    if reply is not None:
                        await websocket.send(json.dumps(reply))
                        continue
                    message = json.dumps(forward)
                result = bridge.handle_text(connection_id, message)
                await websocket.send(json.dumps(result))
        finally:
            if watcher is not None:
                watcher.cancel()
            bridge.disconnect(connection_id)

    return ws_handler


def main():
    """Main entry point for the API service"""
    # S1-2: validate the whole runtime configuration before anything starts.
    # On any violation: log the rule codes and keys (never secret values), exit EX_CONFIG.
    try:
        cfg = active_config()  # seeds the last-known-good snapshot
    except ConfigError as exc:
        logging.basicConfig(level=logging.INFO, stream=sys.stdout)
        logging.critical('%s', exc)
        sys.exit(78)

    logging.basicConfig(
        level=getattr(logging, cfg['LOG_LEVEL'], logging.INFO),
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        stream=sys.stdout
    )
    if cfg.uses_synthetic_values:
        logging.warning('Config: %d safety key(s) use synthetic SIM defaults (mode=%s)', len(cfg.synthetic_keys), cfg.mode)
    logging.info('Config: mode=%s %s', cfg.mode, cfg.config_hash)

    host = cfg['API_HOST']
    port = cfg['API_PORT']
    ws_port = cfg['API_WS_PORT']
    if not (1 <= port <= 65535) or not (1 <= ws_port <= 65535):
        logging.error('API_PORT and API_WS_PORT must be between 1 and 65535 for the service')
        sys.exit(78)

    if ws_serve is None:
        logging.error('websockets package is required for /ws/control channel: %s', WS_IMPORT_ERROR)
        sys.exit(1)
    
    robot_name = cfg['ROBOT_NAME']

    logging.info(f"TurboPi API Backend starting...")
    logging.info(f"Robot Name: {robot_name}")
    logging.info(f"Listening on {host}:{port}")
    logging.info(f"Health endpoint: http://{host}:{port}/health")

    # Start websocket control channel in a background thread.
    try:
        arbiter = APIHandler.get_control_arbiter()
    except Exception as exc:
        logging.exception('Failed to initialize control arbiter')
        sys.exit(1)
    install_stop_on_exit(arbiter)
    bridge = ControlWebSocketBridge(arbiter)
    ui_port = cfg['UI_PORT']

    # E5.2/E5.4: TLS on every listener (plaintext only on loopback) and a mandatory credential store.
    try:
        tls_ctx = require_transport(host, cfg['API_TLS_CERT'], cfg['API_TLS_KEY'])
    except (PermissionError, OSError, ssl_error) as exc:
        logging.critical('%s', exc)
        sys.exit(78)
    if not cfg['AUTH_STATE_DIR']:
        logging.critical('E_CONFIG: AUTH_STATE_DIR is required (owner-only directory for the client store)')
        sys.exit(78)
    auth = AuthService(ClientStore(os.path.join(cfg['AUTH_STATE_DIR'], 'clients.json')), cfg['AUTH_STATE_DIR'],
                       secure_cookie=tls_ctx is not None)
    APIHandler._auth = auth
    ws_handler = build_ws_handler(bridge, ui_port, auth=auth)
    if cfg['CAMERA_SERVICE_URL']:
        try:
            from camera.server import load_token
            APIHandler._camera_upstream = CameraUpstream(cfg['CAMERA_SERVICE_URL'], load_token(cfg['CAMERA_SERVICE_TOKEN_FILE']),
                                                         cfg['CAMERA_SERVICE_CA_FILE'])
        except (ValueError, OSError) as exc:
            logging.critical('E_CONFIG: camera service upstream unusable: %s', exc)
            sys.exit(78)
        logging.info('Camera: relaying the camera service (video only)')
    scheme = 'wss' if tls_ctx else 'ws'

    def run_websocket_server():
        async def runner():
            async with ws_serve(ws_handler, host, ws_port, ssl=tls_ctx, subprotocols=[WS_SUBPROTOCOL],
                                max_size=4096):
                logging.info(f"Control WebSocket listening on {scheme}://{host}:{ws_port}/ws/control")
                while True:
                    APIHandler.get_control_arbiter().check_safety()
                    await asyncio.sleep(0.05)

        asyncio.run(runner())

    threading.Thread(target=run_websocket_server, daemon=True).start()

    # Use a threaded server so long-running stream handlers do not block all API routes.
    server = make_http_server(host, port, APIHandler, tls_ctx)
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("\nShutting down API service...")
        server.shutdown()
        sys.exit(0)


if __name__ == '__main__':
    main()
