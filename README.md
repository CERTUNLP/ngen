![Black Logo](https://github.com/certunlp/ngen/blob/main/ngen/static/img/ngenlogo_big_light.png?raw=true)

<h2 align="center">Incident Response Management System</h2>

<p align="center">
<a href="https://github.com/certunlp/ngen/actions"><img alt="Actions Status" src="https://github.com/certunlp/ngen/actions/workflows/backend-dev.yml/badge.svg"></a>
<a href="https://github.com/certunlp/ngen/actions"><img alt="Actions Status" src="https://github.com/certunlp/ngen/actions/workflows/frontend-dev.yml/badge.svg"></a>
<img alt="Version" src="https://img.shields.io/badge/version-0.1.0-brightblue">
<a href="https://www.gnu.org/licenses/gpl-3.0"><img alt="License: GPL v3" src="https://img.shields.io/badge/License-GPLv3-blue.svg"></a>
<a href="https://github.com/certunlp/ngen"><img alt="Code style: black" src="https://img.shields.io/badge/code%20style-black-000000.svg"></a>
</p>

Ngen is a powerful security incident management system designed specifically for CSIRTs. It streamlines incident
tracking, automates repetitive tasks through integration with tools like IntelMQ, Cortex, Kintun, and MISP, and enhances
team collaboration. With features like artifact management, auditing, secure communication, and report generation, Ngen
empowers CSIRTs to respond swiftly to cyber threats, ensuring detailed documentation and thorough analysis of each
incident.

![Example Preview](https://github.com/certunlp/ngen/blob/main/docs/images/preview1.png?raw=true)

## Requirements

- Git
- Docker
- Docker Compose


## 🚀 Run with the install script

```bash
bash <(wget -qO- https://raw.githubusercontent.com/CERTUNLP/ngen/main/install.sh)
```

Installation and startup takes several minutes to complete. Check it in docker compose logs for the ngen-django container.

The application runs on different ports:

Production (over HTTPS):
- Frontend and Backend: Port 443 (Backend uses /api path)

Development (over HTTP):
- Frontend: Port 3000
- Backend: Port 8000

Important: Configure production environment variables for security.


## ✨ Default credentials

```
ngen:ngen
```


## Detailed manual installation

### Get the code

```bash
git clone https://github.com/CERTUNLP/ngen.git
cd ngen
```

### Start the app in Docker on production

This uses image from Docker Hub. It is useful for production. Please edit the `.env` file before running the command.

```bash
cd docker
cp .env/ngen.prod.env.example .env/ngen.prod.env # Edit the .env file
docker compose up
```

### Start the app in Docker on development

This builds the image locally. It is useful for development and testing.

```bash
cd docker
cp .env/ngen.dev.env.example .env/ngen.dev.env # Edit the .env file if needed
docker compose -f docker-compose.dev.yml up
```


### Upgrading a running installation

```bash
python manage.py migrate            # the entrypoint of the image already runs it
python manage.py syncgroups --dry-run   # what the shipped groups would be granted
python manage.py syncgroups         # grant it; nothing is revoked
```

- A release that splits a permission grants the new ones, in its migration, to every group and user that held the old one, so nobody loses what they could do. The one exception is the email queue, below.
- `syncgroups` brings the shipped groups in line with `ngen/fixtures/group.json`, which is only loaded on a brand new installation. It grants every permission the fixture gives to a group and the group does not hold, including the ones an administrator took away on purpose, and creates a shipped group again if it was deleted; it never revokes anything unless `--prune` is given. Look at `--dry-run` first, and use `--group <name>` to bring only one group in line.
- The web interface receives the permissions of a user when they log in and keeps that list for the whole session; reloading the page or renewing the token does not refresh it. After an upgrade, or after any change to the permissions of a user or of one of their groups, the user has to **log out and log in again** to see the buttons and menus of the permissions they were granted. The API checks the permissions on every request, so only what is shown is out of date, never what is allowed.
- Email queue: it is a panel to debug ngen and how it works, for an administrator. Of the shipped groups only Administrator sees it and acts on it: the migration takes from Analist, Incident Responder and Network Admin every permission they held on email messages. Groups made by hand and permissions granted to a user directly are not touched. What changes for the members of those three groups: they no longer see the queue, which is also the only screen that lists the mail ngen fetched from its inbox and the messages that failed; they can no longer compose a message through `POST /api/emailmessage/send_email/`; and with `EMAIL_AUTO_SEND` off, the notifications their work queues wait until an administrator sends them, where an analyst could send them before. The mail ngen sends by itself when cases and events are created or change does not depend on any of these permissions. To work the queue from the web interface a user needs `view_emailmessage` together with the permission of the action.
- Email messages are records of the mail system, so `/api/emailmessage/` is read only: nothing creates, edits or deletes a message through it (`POST`, `PUT`, `PATCH` and `DELETE` answer 405, or 403 without the model permission of the method) and no field is written. What is done to a message is done through its actions, each with a permission of its own: sending, resending and retrying need `send_emailmessage`, cancelling a message, whether it is pending or on its way, `cancel_emailmessage`, and composing a new message (`send_email/`) `add_emailmessage` together with `send_emailmessage`. The other permissions of the model (`change_emailmessage`, `delete_emailmessage`) open nothing.
- A message ngen received, a bounce included, is only read: it is never sent, resent or retried. It is marked as received (`is_inbound`) when it is fetched. The migration marks the messages already stored only when it can tell for sure: the ones in the sent status (a received message was always stored as sent) whose senders do not include `EMAIL_SENDER`, and only if that address is among the senders of some stored sent message. So it marks nothing if the address is not configured, was changed, or is written in another form when the migration runs, and it leaves as sent a reply somebody wrote by hand from that same address. The one thing it gets wrong: a message already delivered from an address ngen no longer uses is marked as received. The migration stops, to be run again, if the settings store (Redis) does not answer while there are sent messages to look at. A message ngen sent is sent when it is pending or was cancelled, resent as a copy once it is no longer on its way (sent or cancelled), and retried, once, when it failed after running out of retries.
- The queue is released by default: `EMAIL_AUTO_SEND` is on unless the environment or the settings page turn it off, so every message is sent as soon as ngen writes it and nobody has to release it. An installation that turned it off keeps it off across upgrades.

### Detailed configuration

There are four configuration files in the `docker/.env` directory. You can edit them to customize the app.

- `ngen.base.env`: Base configuration for the app, shared by all environments and overriden by other files.
- `ngen.base.db.env`: Database configuration for the app, shared by all environments and overriden by other files.
- `ngen.dev.env`: Development environment configuration for the app.
- `ngen.prod.env`: Production environment configuration for the app.

Important environment variables:

- DJANGO_SECRET_KEY: A secret key for a particular Django installation. This is used to provide cryptographic signing, and should be set to a unique, unpredictable value.
- DJANGO_ALLOWED_HOSTS: Is a list of domain names that API Django site can serve. This is a security measure to prevent HTTP Host header attacks, which are possible even under many seemingly-safe web server configurations. Example: 127.0.0.1,localhost,ngen.yourdomain.com
- DJANGO_CORS_ALLOWED_ORIGINS: A list of origins that are authorized to make cross-site HTTP requests. Keep empty to disable CORS, you can keep it empty for testing purposes. Example: https://ngen.yourdomain.com

- VITE_APP_API_HOST: The host of the API Django site. Keep empty to use the same host as the frontend.
- VITE_APP_API_PORT: The port of the API Django site. Keep empty to use the same port as the frontend.
- VITE_APP_API_PATH: The path of the API Django site. Default is `/api`.

- EMAIL_HOST: The host to use for sending email.
- EMAIL_AUTO_SEND: Whether ngen sends every email as soon as it writes it. Default is `true`; with `false` the emails wait in the email queue until an administrator sends them.
- EMAIL_PORT: The port to use for the SMTP server. 
