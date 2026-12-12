-- API key expiry and rotation. NULL expires_at = never expires, so existing keys stay valid.
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS rotated_from uuid REFERENCES api_keys(id);
