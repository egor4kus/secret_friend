import smtplib
import ssl
from email.message import EmailMessage
from .telegram import TelegramError


def deliver(service, telegram, config):
    job = service.next_delivery()
    if not job:
        return False
    if job.get('obsolete'):
        return True
    try:
        if job['channel'] == 'telegram':
            telegram.send(job['destination'], job['text'], job.get('buttons'))
        else:
            if not config.mail_configured:
                service.complete_delivery(job, False, True)
                return True
            message = EmailMessage()
            message['Subject'] = 'Тайный друг'
            message['From'] = config.smtp_from
            message['To'] = job['destination']
            message.set_content(job['text'])
            context = ssl.create_default_context()
            if config.smtp_mode == 'ssl':
                server = smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=20, context=context)
            else:
                server = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=20)
            with server:
                if config.smtp_mode == 'starttls':
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                server.login(config.smtp_user, config.smtp_password)
                server.send_message(message)
        service.complete_delivery(job, True)
    except TelegramError as exc:
        service.complete_delivery(job, False, exc.code in (400, 403))
    except (smtplib.SMTPException, OSError, TimeoutError, ValueError):
        service.complete_delivery(job, False)
    return True
