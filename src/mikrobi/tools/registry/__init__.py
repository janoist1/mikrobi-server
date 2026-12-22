"""SV-023 interface 1. One Registry per simulated device on the session owner loop.

Preconditions
* The owner supplies one monotonic ms clock and a pure current(Peer) predicate checking
  socket identity, live turn fence if applicable, and AccessControl.is_current(admission).
  Replace the peer on any policy or advertised capability change. Never derive it from a call.
* Pass only a complete proposal (name and original UTF-8 argument bytes) to reserve.
  Only the owner sets TTL, retry ID or readback target. A ticket is private to the owner.
* Registered doubles make one synchronous nonblocking handoff. Deliver result bytes through
  the supplied callback on this loop. Drive expire at deadlines, also when idle.

Postconditions and invariants
* Check scope before lookup and again at claim. Denial, invalid shape and saturation
  consume no ID or slot. No dispatch right escapes on a retry. Only a fresh ticket can
  be claimed, once, strictly before its original deadline. Reads never enter replay.
* Cancel before claim fails. Once claimed, cancellation withdraws local interest only.
  Only the bound completion can settle a claim. A claimed write without a definitive
  answer becomes unknown at expiry or simulated restart. Late answers cannot change it.
* Poll only while live. Recheck the turn fence before emitting any response. An authorized
  retry returns the saved outcome even after reconnect. Only fresh explicit status readback
  clears the reconciliation requirement. The stored unknown remains unknown.
* Preserve this instance and its ID counter across reconnect and simulated restart.
  SV-025 owns durable transactions before any external effects can be enabled.
"""
