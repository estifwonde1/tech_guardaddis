CREATE TABLE IF NOT EXISTS users (
  telegram_id BIGINT PRIMARY KEY, language TEXT NOT NULL DEFAULT 'en' CHECK (language IN ('en','am')),
  display_name TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS user_events (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
  event_type TEXT NOT NULL CHECK (event_type IN ('booking_started')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS user_events_type_created_idx ON user_events(event_type,created_at);
CREATE TABLE IF NOT EXISTS bookings (
  id BIGSERIAL PRIMARY KEY, request_id UUID, user_id BIGINT NOT NULL REFERENCES users(telegram_id),
  service TEXT NOT NULL CHECK (service IN ('check_device','shop_with_me')),
  device_type TEXT NOT NULL CHECK (device_type IN ('phone','laptop','tablet')), device_plan TEXT NOT NULL DEFAULT 'single' CHECK (device_plan IN ('single','package')),
  area TEXT NOT NULL, slot_id TEXT NOT NULL, slot_label TEXT NOT NULL, phone TEXT NOT NULL,
  price INTEGER NOT NULL CHECK (price >= 0),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('awaiting_deposit','awaiting_verification','pending','assigned','done','cancelled','no_show')),
  deposit_required INTEGER NOT NULL DEFAULT 0 CHECK (deposit_required >= 0), deposit_deadline TIMESTAMPTZ,
  slot_starts_at TIMESTAMPTZ, rescheduled BOOLEAN NOT NULL DEFAULT false,
  assigned_user_id BIGINT, assigned_name TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS request_id UUID;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS device_plan TEXT NOT NULL DEFAULT 'single' CHECK (device_plan IN ('single','package'));
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS deposit_required INTEGER NOT NULL DEFAULT 0 CHECK (deposit_required >= 0);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS deposit_deadline TIMESTAMPTZ;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS slot_starts_at TIMESTAMPTZ;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS rescheduled BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_status_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_status_check CHECK (status IN ('awaiting_deposit','awaiting_verification','pending','assigned','done','cancelled','no_show'));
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
CREATE TABLE IF NOT EXISTS payments (
  id BIGSERIAL PRIMARY KEY,
  booking_id BIGINT NOT NULL REFERENCES bookings(id),
  payment_type TEXT NOT NULL CHECK (payment_type IN ('deposit','balance')),
  amount INTEGER NOT NULL CHECK (amount > 0),
  method TEXT NOT NULL CHECK (method IN ('telebirr','bank','cash')),
  reference TEXT,
  status TEXT NOT NULL DEFAULT 'verified' CHECK (status IN ('pending','verified','rejected')),
  refund_status TEXT NOT NULL DEFAULT 'none' CHECK (refund_status IN ('none','due','refunded')),
  refunded_by BIGINT, refunded_at TIMESTAMPTZ,
  worker_id BIGINT,
  paid_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  processed_at TIMESTAMPTZ
);
ALTER TABLE payments ADD COLUMN IF NOT EXISTS refund_status TEXT NOT NULL DEFAULT 'none' CHECK (refund_status IN ('none','due','refunded'));
ALTER TABLE payments ADD COLUMN IF NOT EXISTS refunded_by BIGINT;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS refunded_at TIMESTAMPTZ;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS proof_file_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS payments_reference_unique ON payments(lower(reference)) WHERE reference IS NOT NULL;
CREATE INDEX IF NOT EXISTS payments_booking_type_status_idx ON payments(booking_id,payment_type,status);
CREATE INDEX IF NOT EXISTS payments_paid_at_idx ON payments(paid_at) WHERE status='verified';
CREATE TABLE IF NOT EXISTS booking_reminders (
  id BIGSERIAL PRIMARY KEY,
  booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
  reminder_type TEXT NOT NULL CHECK (reminder_type IN ('48h','day_of')),
  recipient_kind TEXT NOT NULL CHECK (recipient_kind IN ('client','worker','team')),
  recipient_id BIGINT NOT NULL,
  slot_starts_at TIMESTAMPTZ NOT NULL,
  message_text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'sending' CHECK (status IN ('sending','sent','failed')),
  attempted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  sent_at TIMESTAMPTZ,
  error_type TEXT,
  UNIQUE(booking_id,reminder_type,recipient_kind,recipient_id,slot_starts_at)
);
