import os

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'a_very_secret_key_for_dev')
    DATABASE = 'database.db'
    TWILIO_ACCOUNT_SID = os.environ.get('TWILIO_ACCOUNT_SID')
    TWILIO_AUTH_TOKEN = os.environ.get('TWILIO_AUTH_TOKEN')
    TWILIO_PHONE_NUMBER = os.environ.get('TWILIO_PHONE_NUMBER')
    # Google Cloud credentials are typically handled via GOOGLE_APPLICATION_CREDENTIALS environment variable
    # or by explicit client initialization. For MVP, we assume GOOGLE_APPLICATION_CREDENTIALS is set.

    # Base URL for the ngrok tunnel or public server where Twilio can reach your app
    # IMPORTANT: Update this when your ngrok URL changes or when deploying
    NGROK_BASE_URL = os.environ.get('NGROK_BASE_URL', 'YOUR_NGROK_URL_HERE')
