CREATE TABLE IF NOT EXISTS users (
  telegram_id BIGINT PRIMARY KEY, language TEXT NOT NULL DEFAULT 'en' CHECK (language IN ('en','am')),
  display_name TEXT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS bookings (
  id BIGSERIAL PRIMARY KEY, request_id UUID, user_id BIGINT NOT NULL REFERENCES users(telegram_id),
  service TEXT NOT NULL CHECK (service IN ('check_device','shop_with_me')),
  device_type TEXT NOT NULL CHECK (device_type IN ('phone','laptop','tablet')),
  area TEXT NOT NULL, slot_id TEXT NOT NULL, slot_label TEXT NOT NULL, phone TEXT NOT NULL,
  price INTEGER NOT NULL CHECK (price >= 0),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','assigned','done','cancelled','no_show')),
  assigned_user_id BIGINT, assigned_name TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS request_id UUID;
CREATE UNIQUE INDEX IF NOT EXISTS bookings_user_request_uq ON bookings(user_id,request_id) WHERE request_id IS NOT NULL;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_slot_id_key;
DROP INDEX IF EXISTS bookings_slot_active_uq;
DROP INDEX IF EXISTS bookings_slot_reserved_uq;
CREATE UNIQUE INDEX IF NOT EXISTS bookings_worker_slot_uq ON bookings(slot_id,assigned_user_id) WHERE status='assigned' AND assigned_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS bookings_user_status_idx ON bookings(user_id,status,created_at DESC);
CREATE TABLE IF NOT EXISTS support_messages (
  team_message_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(telegram_id),
  user_message_id BIGINT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ratings (
  booking_id BIGINT PRIMARY KEY REFERENCES bookings(id), user_id BIGINT NOT NULL REFERENCES users(telegram_id),
  rating SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5), comment TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ask_us_limits (
  user_id BIGINT PRIMARY KEY REFERENCES users(telegram_id),
  window_started TIMESTAMPTZ NOT NULL,
  count INTEGER NOT NULL CHECK (count >= 1)
);
