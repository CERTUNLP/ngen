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

### Upgrading an existing installation

Pull the new image (or the code) and start the app again: the container applies the pending database migrations on start, there is nothing else to run.

The groups of `ngen/fixtures/group.json` (Administrator, Analist, Incident Responder, Network Admin) are only loaded on a brand new installation, so that the changes an administrator made to them are kept. When a release changes what a shipped group holds, a migration applies that change, and only that change, to the installations already running. The permissions added to a group by hand, the groups created by an administrator and a shipped group that was renamed are never touched.

The migration `0040_network_admin_group_permissions` repairs the "Network Admin" group this way. The group had been shipped with the permissions of other roles, and without the ones to read what belongs to the networks of the user:

- revoked: `delete_event_network_admin`, `change_network_network_admin`, `change_taxonomy`, `delete_taxonomy`, `add_edge`, `add_artifact`, `view_emailmessage`, `view_group`, `view_permission`, `view_minified_user`, `view_minified_case`, `view_minified_artifact` and the four of `communicationchanneltyperelation`;
- granted: `view_event_network_admin`, `view_evidence_network_admin`, `view_network_network_admin`, `view_networkentity_network_admin`, `view_contact_network_admin`, `view_minified_state`, `view_minified_tag` and `view_taxonomy`.

A revoked permission that an administrator does want the group to hold (it cannot be told apart from the one shipped by mistake) has to be granted again after upgrading.

Two cases are left to review by hand, in the admin site, against the "Network Admin" entry of `ngen/fixtures/group.json`:

- the group was renamed: the migration looks for it by its name and leaves it as it is;
- the installation is older than the fixture written with permission names: its groups were loaded from permission ids, which meant different permissions on each installation. The migration runs there too, but the group may hold other permissions it should not.

To compare the shipped groups of an installation with the fixture, and to bring them in line (the groups are looked up by their name: one that was renamed or deleted is created again):

```bash
python manage.py syncgroups --dry-run                           # what the shipped groups are missing
python manage.py syncgroups                                     # grant it, nothing is revoked
python manage.py syncgroups --group "Network Admin" --prune --dry-run   # also what the group holds beyond the fixture
```

`--prune` revokes every permission the fixture does not define, the ones added by hand included: review the `--dry-run` output before running it without it.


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
- EMAIL_PORT: The port to use for the SMTP server. 
