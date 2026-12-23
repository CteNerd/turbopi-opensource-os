#!/usr/bin/env python3
"""WebSocket control bridge for manual teleoperation messages."""

import json
import logging
from typing import Optional


logger = logging.getLogger(__name__)


class ControlWebSocketBridge:
    """Protocol bridge between websocket messages and the control arbiter."""

    def __init__(self, arbiter):
        self.arbiter = arbiter
        self.active_connection_id: Optional[int] = None

    def connect(self, connection_id: int) -> None:
        """Register a new active control connection, replacing any old one."""
        if self.active_connection_id is not None and self.active_connection_id != connection_id:
            self.arbiter.on_disconnect()
        self.active_connection_id = connection_id
        self.arbiter.heartbeat()

    def disconnect(self, connection_id: int) -> dict:
        """Handle control disconnect and force immediate stop for safety."""
        if self.active_connection_id != connection_id:
            return {'status': 'ignored'}
        self.active_connection_id = None
        return self.arbiter.on_disconnect()

    def handle_text(self, connection_id: int, payload: str) -> dict:
        """Process JSON control messages and route them through safety checks."""
        if self.active_connection_id != connection_id:
            return {'status': 'ignored', 'message': 'inactive_connection'}

        try:
            message = json.loads(payload)
        except json.JSONDecodeError:
            return {'status': 'error', 'message': 'invalid_json'}

        message_type = message.get('type')
        if message_type == 'heartbeat':
            self.arbiter.heartbeat()
            return {'status': 'ok', 'type': 'heartbeat'}

        if message_type == 'stop':
            return self.arbiter.stop()

        if message_type == 'drive':
            # Tag the command with the arm epoch at receipt (or the epoch the client
            # last saw, if it sends one). If a disarm, E-stop or re-arm happens before
            # it is applied, the arbiter rejects it (E_SESSION) instead of moving.
            # The server epoch is captured at receipt. A client epoch must equal it
            # *now*, before waiting on the arbiter: a future epoch could otherwise
            # become valid behind a concurrent arm (PR #103 review). The arbiter
            # re-checks the receipt epoch when it applies the command.
            epoch = self.arbiter.current_epoch()
            client_epoch = message.get('arm_epoch', epoch)
            if not isinstance(client_epoch, int) or isinstance(client_epoch, bool):
                return {'status': 'error', 'message': 'invalid_arm_epoch'}
            if client_epoch != epoch:
                # Rejected before heartbeat(): a stale or future command never feeds the deadman.
                return {'status': 'blocked', 'code': 'E_SESSION',
                        'message': f'stale command (epoch {client_epoch}, current {epoch})'}
            self.arbiter.heartbeat()
            try:
                linear = float(message.get('linear', 0.0))
                angular = float(message.get('angular', 0.0))
                lateral = float(message.get('lateral', 0.0))
            except (TypeError, ValueError):
                return {'status': 'error', 'message': 'invalid_drive_values'}
            return self.arbiter.apply_drive(linear, angular, epoch=epoch, lateral_mps=lateral)

        if message_type == 'head':
            if bool(message.get('center', False)):
                return self.arbiter.center_head()
            try:
                pan_deg = float(message.get('pan_deg', 0.0))
                tilt_deg = float(message.get('tilt_deg', 0.0))
            except (TypeError, ValueError):
                return {'status': 'error', 'message': 'invalid_head_values'}
            return self.arbiter.apply_head(pan_deg, tilt_deg)

        logger.warning('Unknown control websocket message type: %s', message_type)
        return {'status': 'error', 'message': 'unknown_message_type'}