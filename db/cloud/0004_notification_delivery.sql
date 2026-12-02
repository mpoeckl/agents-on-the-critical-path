GRANT UPDATE (status, attempts, next_attempt_at, delivered_at)
    ON OBJECT::xs.notification_request TO [notification-service];
GO
