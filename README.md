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

### Integrations: a contact's networks by email

Another system that holds people's emails can ask ngen which networks a contact is responsible for, to authorize its own users with ngen's constituency:

```
GET /api/contact/networks/?email=soporte@cert.unlp.edu.ar
```

It answers the contact (name, username, type, role, priority and `priority_severity`, the number behind the name of the priority, both `null` for a contact without one) and the active networks it is directly attached to (`cidr`, `domain`, `type` and its entity), or 404 when no email contact matches whole, ignoring case; an `email` that is missing, longer than 255 characters or not a well formed address is a 400, so a contact whose username is not one cannot be looked up. An email contact is only loaded with such an address, in the form and in the api, but one loaded before that rule may still carry something else. Subnetworks are implied by the networks returned and are not listed.

Give the calling system an account of its own with just the permission `Can look up a contact and its active networks by email` (`ngen.view_contact_networks`) and an API token from `POST /api/token/simple/` with its credentials, to be sent as `Authorization: Token <key>`. The Administrator and Analist roles have the permission too. The lookup is rate limited per account (`NGEN_THROTTLE_CONTACT_NETWORKS`, default `120/min`).
