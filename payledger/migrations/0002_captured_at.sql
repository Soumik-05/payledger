-- When the capture happened (gateway time). Reconciliation uses it for the settlement cut-off:
-- gateways pay out on T+1/T+2, so a capture from today is not yet "missing" from today's file.
ALTER TABLE payments ADD COLUMN captured_at TIMESTAMPTZ;

UPDATE payments p
   SET captured_at = e.gateway_created_at
  FROM webhook_events e
 WHERE e.payment_id = p.payment_id
   AND e.event_type = 'payment.captured'
   AND p.captured_amount > 0
   AND p.captured_at IS NULL;

CREATE INDEX payments_captured_at_idx ON payments (captured_at) WHERE captured_amount > 0;
