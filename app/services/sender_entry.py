"""Create a sender. Schedule edits and existing queues always belong to dispatch."""


def sender_fields(*, name, email, smtp_host, smtp_port, smtp_username, smtp_password,
                 password_env, daily_limit, start, end, zone, windows, delay_min, delay_max,
                 enable_open_tracking):
    """One mapping and one encryption boundary for both new-sender adapters."""
    from app.services.secrets import encrypt_secret

    address = email.strip().lower()
    return dict(
        name=name,
        email=address,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_username=smtp_username or address,
        password_env=password_env or None,
        smtp_password_encrypted=encrypt_secret(smtp_password) if smtp_password else None,
        daily_limit=daily_limit,
        window_start=start,
        window_end=end,
        send_timezone=zone,
        send_windows_json=windows,
        random_delay_min_seconds=delay_min,
        random_delay_max_seconds=delay_max,
        enable_open_tracking=enable_open_tracking,
    )
