# Lịch sử migration hội thoại

> Ghi chú migration từ tài liệu CHAT_API.md cũ. Contract hiện tại xem [Chat](../api/CHAT.md); schema xem [Database](../architecture/Database.md).

Use the [canonical Alembic branch](../../README.md#migration-database) to provision or upgrade the database.

The migration preserves all trips and messages, creates a Conversation per existing
Trip, and backfills messages.conversation_id. Legacy messages.trip_id remains
nullable for compatibility; all new chat writes use conversation_id. Conversation
ownership has RLS; authenticated clients can read their conversations/messages,
while writes go through the backend. service_role retains CRUD grants. No existing
message content or trip is deleted. Old Conversations already linked to legacy
Trips are kept as-is; prepare-trip rejects relinking them.

