# Socialgram ✨

Socialgram is a Django social app with a post feed, real-time messaging, group chat, and browser calls. New accounts verify their email with a six-digit code.

[Live demo](https://socialgram-ijnh.onrender.com/) · [Performance measurements](PERFORMANCE.md) · [Production setup and migration](docs/deployment.md)

In the local benchmark with 40 posts, feed SQL queries dropped from **147 to 13** and inbox queries from **150 to 7**.

## 🚀 Features

### Core Social Features
- **User Authentication:** Email verification at signup, login, and password reset links. Brevo delivers verification codes and reset emails over HTTPS.
- **Custom Profiles:** Upload avatars, write bios, update locations, and view activity stats.
- **Posts & Feed:** Create posts with images and captions. The feed shows recent posts first and filters out posts from blocked accounts.
- **Interactions:** Like posts, leave comments, and share content seamlessly.
- **Connections:** Connect with friends and build your network.

### ⚡ Real-Time Capabilities (WebSockets & Channels)
- **Live 1-on-1 Messaging:** Send and receive messages instantly without refreshing the page.
- **Group Chats:** Create dynamic group conversations.
- **WebRTC Video & Voice Calls:** High-quality peer-to-peer video and audio calling right in the browser, featuring a seamless toggle between voice and video modes, and call-merging functionality.
- **Instant Notifications:** Get live toast notifications when someone likes your post, comments, sends a message, or calls you.

### 🛡️ Advanced Settings & Privacy
- **Screen Time Tracker:** A live, background JavaScript tracker that calculates exactly how many active minutes you spend on the app, visualized with a beautifully rendered 7-day Chart.js graph.
- **Account Management:** Securely delete your account verified via an emailed 6-digit One-Time Password (OTP).
- **User Blocking:** Block unwanted users. Blocked users are automatically removed from your connections, and their content is hidden from your feed.

## 🛠️ Tech Stack

- **Backend:** Python, Django 6.1, Django Channels (WebSockets for real-time functionality)
- **Frontend:** HTML5, CSS3, Vanilla JavaScript, Chart.js (for Screen Time analytics)
- **Real-Time Video/Audio:** WebRTC
- **Database:** SQLite (default for development), configurable for PostgreSQL.
- **Authentication:** Django Auth, `python-dotenv` for managing environment variables.

## 💻 Local Development Setup

### 1. Clone the repository
```bash
git clone https://github.com/shivambegins/Socialgram.git
cd Socialgram
```

### 2. Create and activate a virtual environment with Python 3.12 or later
```bash
python -m venv venv
# On Windows:
venv\Scripts\activate
# On macOS/Linux:
source venv/bin/activate
```

### 3. Install Dependencies
```bash
pip install -r requirements.txt
```

### 4. Configure transactional email

Password reset links and account deletion codes use [Brevo's transactional email API](https://developers.brevo.com/docs/send-a-transactional-email) over HTTPS. [Render Free blocks outbound SMTP ports](https://render.com/docs/free). Gmail app passwords and Brevo SMTP credentials cannot be used for this integration.

For development, use an untracked `.env` file next to `manage.py`. In production, set the values directly in Render under **Environment**. Never commit credentials.

| Setting | Value |
| --- | --- |
| `BREVO_API_KEY` | A private Brevo v3 API key from the [API Keys tab](https://app.brevo.com/settings/keys/api). |
| `BREVO_SENDER_EMAIL` | The verified sender's bare email address, without a display name. Verify the sender and authenticate its domain in Brevo. |
| `SECRET_KEY` | A private, randomly generated Django secret that stays the same across restarts. Required on Render. |
| `DEBUG` | Set to `False` in production. |
| `ALLOWED_HOSTS` | The actual hostnames of the service, separated by commas. |
| `DATABASE_URL` | A durable database connection for production. Migrate existing data before switching databases. |

Use **Save only** while preparing a Render rollout. Confirm the existing database and uploaded media are backed up first. Local SQLite and uploaded files on Render Free can disappear during a redeploy. The build uses Python 3.12.16 and `bash build.sh`. Existing manually created services may need these settings applied separately. Revoke old credentials and remove obsolete SMTP variables once they are no longer in use. Changing the Django secret invalidates old sessions and password reset links. Request fresh deletion codes after upgrading.

### 5. Apply migrations and check the installation

```bash
python manage.py migrate
python manage.py check
python manage.py test
```

Tests use a simulated Brevo response and do not send real email. See [the performance review](PERFORMANCE.md) for the query measurements.

For a live delivery check, use a dedicated test account you own. Request a password reset and compare Brevo's transactional logs with the inbox and spam folder. The reset page always gives a generic response to protect account privacy. For account deletion, request a code and stop before submitting it. Entering a valid code permanently deletes the account.

- Missing key or sender errors in the application logs refer to the environment settings above.
- For HTTP 401 or 403, check the API key, transactional email access and Brevo account restrictions. For 429, check rate limits. For a timeout or 5xx, check provider availability before retrying.
- A successful API response confirms acceptance. Brevo's delivery logs show whether the mailbox accepted the email. Check sender verification, domain authentication, bounces and suppression if mail is missing.

### 6. Start the Development Server
Because this app relies heavily on WebSockets, it runs via an ASGI server. 
```bash
python manage.py runserver
```
Visit `http://127.0.0.1:8000/` in your browser!

---


