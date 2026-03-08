import os
import json
from flask import Flask, request, jsonify, render_template, g
from twilio.twiml.voice_response import VoiceResponse, Gather
from twilio.rest import Client
from google.cloud import texttospeech
from google.cloud import speech
import sqlite3
from datetime import datetime

from config import Config
from database import init_db, get_db

app = Flask(__name__)
app.config.from_object(Config)

# Initialize Twilio Client
twilio_client = Client(app.config['TWILIO_ACCOUNT_SID'], app.config['TWILIO_AUTH_TOKEN'])

# Initialize Google Cloud TTS and STT Clients
tts_client = texttospeech.TextToSpeechClient()
stt_client = speech.SpeechClient()

# Ensure database is initialized on startup
with app.app_context():
    init_db()

# --- Database Helpers ---
@app.before_request
def before_request():
    g.db = get_db()

@app.teardown_request
def teardown_request(exception):
    db = getattr(g, 'db', None)
    if db is not None:
        db.close()

def query_db(query, args=(), one=False):
    cur = g.db.execute(query, args)
    rv = cur.fetchall()
    cur.close()
    return (rv[0] if rv else None) if one else rv

def execute_db(query, args=()):
    cur = g.db.execute(query, args)
    g.db.commit()
    cur.close()
    return cur.lastrowid

# --- Google Cloud TTS Helper (for more natural speech if needed, but Twilio's say is simpler for MVP) ---
def synthesize_speech_to_audio_url(text, lang_code='hi-IN', voice_name='hi-IN-Wavenet-A'):
    # For MVP, we'll rely on Twilio's <Say> verb with language='hi-IN'
    # If we were to use Google TTS, we'd need to generate audio and host it publicly.
    # This function is left as a placeholder/example for future enhancement.
    # For now, we'll return None and use Twilio's built-in TTS.
    return None

# --- Routes ---
@app.route('/')
def index():
    return render_template('index.html')

# API to create a lead and trigger an outbound call
@app.route('/api/leads', methods=['POST'])
def create_lead_and_call():
    data = request.get_json()
    phone_number = data.get('phone_number')
    property_type = data.get('property_type')

    if not phone_number or not property_type:
        return jsonify({'error': 'Phone number and property type are required'}), 400

    try:
        lead_id = execute_db(
            "INSERT INTO leads (phone_number, property_type) VALUES (?, ?)",
            (phone_number, property_type)
        )

        # Initiate outbound call via Twilio
        call = twilio_client.calls.create(
            to=phone_number,
            from_=app.config['TWILIO_PHONE_NUMBER'],
            url=f"{app.config['NGROK_BASE_URL']}/twilio/voice?lead_id={lead_id}",
            status_callback=f"{app.config['NGROK_BASE_URL']}/twilio/status_callback",
            status_callback_event=['completed', 'answered'],
            record=True # Enable call recording
        )

        execute_db(
            "INSERT INTO calls (lead_id, twilio_call_sid, status) VALUES (?, ?, ?)",
            (lead_id, call.sid, 'initiated')
        )

        return jsonify({'message': 'Call initiated successfully', 'call_sid': call.sid, 'lead_id': lead_id}), 200

    except Exception as e:
        app.logger.error(f"Error initiating call: {e}")
        return jsonify({'error': str(e)}), 500

# API to get all call history
@app.route('/api/calls', methods=['GET'])
def get_calls():
    calls = query_db(
        """SELECT c.*, l.phone_number, l.property_type 
           FROM calls c JOIN leads l ON c.lead_id = l.id 
           ORDER BY c.created_at DESC"""
    )
    return jsonify([dict(call) for call in calls])

# API to update agent feedback for a call
@app.route('/api/calls/<int:call_id>/feedback', methods=['POST'])
def update_call_feedback():
    call_id = request.view_args['call_id']
    data = request.get_json()
    feedback = data.get('feedback')

    if not feedback:
        return jsonify({'error': 'Feedback is required'}), 400

    execute_db(
        "UPDATE calls SET feedback = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (feedback, call_id)
    )
    return jsonify({'message': 'Feedback updated successfully'}), 200

# --- Twilio Webhooks ---

# Initial voice response for outbound call
@app.route('/twilio/voice', methods=['POST'])
def twilio_voice():
    lead_id = request.args.get('lead_id')
    response = VoiceResponse()
    
    # Store lead_id in the call's custom parameters for later use
    # Twilio doesn't directly support custom parameters in TwiML, 
    # so we'll pass it via redirect URL for each step.

    # Greet the user in Hindi and ask about property interest
    with response.gather(input='speech', action=f'/twilio/gather_interest?lead_id={lead_id}', 
                         language='hi-IN', speechModel='phone_call', 
                         timeout=5, hints='हाँ, नहीं, हाँ जी, नहीं जी, रुचि है, नहीं है') as gather:
        gather.say(voice='Polly.Aditi', language='hi-IN', 
                   message='नमस्ते! क्या आप संपत्ति में निवेश करने में रुचि रखते हैं? कृपया हाँ या नहीं में जवाब दें।')
    
    # If no input, try again or hang up
    response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपकी बात समझ नहीं आई।')
    response.redirect(f'/twilio/gather_interest?lead_id={lead_id}') # Redirect to try again
    
    return str(response)

# Gather interest response
@app.route('/twilio/gather_interest', methods=['POST'])
def twilio_gather_interest():
    lead_id = request.args.get('lead_id')
    speech_result = request.form.get('SpeechResult', '').lower()
    response = VoiceResponse()
    
    call_sid = request.form.get('CallSid')
    
    # Update transcription in DB
    current_call = query_db("SELECT transcription FROM calls WHERE twilio_call_sid = ?", (call_sid,), one=True)
    new_transcription = (current_call['transcription'] or '') + f"\nBot: नमस्ते! क्या आप संपत्ति में निवेश करने में रुचि रखते हैं? कृपया हाँ या नहीं में जवाब दें।\nUser: {speech_result}"
    execute_db("UPDATE calls SET transcription = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (new_transcription, call_sid))

    if 'हाँ' in speech_result or 'हां' in speech_result or 'जी' in speech_result or 'रुचि है' in speech_result:
        execute_db("UPDATE calls SET interest_confirmed = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (True, call_sid))
        with response.gather(input='speech', action=f'/twilio/gather_budget?lead_id={lead_id}', 
                             language='hi-IN', speechModel='phone_call', timeout=5) as gather:
            gather.say(voice='Polly.Aditi', language='hi-IN', 
                       message='बहुत बढ़िया! आपका अनुमानित बजट क्या है? कृपया अंकों में बताएं।')
        response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपकी बात समझ नहीं आई। कृपया अपना बजट अंकों में बताएं।')
        response.redirect(f'/twilio/gather_budget?lead_id={lead_id}')
    elif 'नहीं' in speech_result or 'नहीं है' in speech_result:
        execute_db("UPDATE calls SET interest_confirmed = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (False, call_sid))
        response.say(voice='Polly.Aditi', language='hi-IN', message='कोई बात नहीं। आपके समय के लिए धन्यवाद। अलविदा!')
        response.hangup()
    else:
        response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपकी बात समझ नहीं आई। कृपया हाँ या नहीं में जवाब दें।')
        response.redirect(f'/twilio/gather_interest?lead_id={lead_id}') # Try again

    return str(response)

# Gather budget response
@app.route('/twilio/gather_budget', methods=['POST'])
def twilio_gather_budget():
    lead_id = request.args.get('lead_id')
    speech_result = request.form.get('SpeechResult', '').lower()
    response = VoiceResponse()
    
    call_sid = request.form.get('CallSid')
    
    # Update transcription in DB
    current_call = query_db("SELECT transcription FROM calls WHERE twilio_call_sid = ?", (call_sid,), one=True)
    new_transcription = (current_call['transcription'] or '') + f"\nBot: बहुत बढ़िया! आपका अनुमानित बजट क्या है? कृपया अंकों में बताएं।\nUser: {speech_result}"
    execute_db("UPDATE calls SET transcription = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (new_transcription, call_sid))

    budget = None
    try:
        # Simple extraction for numbers. More robust NLP would be needed for complex cases.
        numbers = [int(s) for s in speech_result.split() if s.isdigit()]
        if numbers:
            budget = max(numbers) # Take the largest number as budget for simplicity
    except ValueError:
        pass

    if budget:
        execute_db("UPDATE calls SET budget = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (budget, call_sid))
        with response.gather(input='speech', action=f'/twilio/gather_location?lead_id={lead_id}', 
                             language='hi-IN', speechModel='phone_call', timeout=5) as gather:
            gather.say(voice='Polly.Aditi', language='hi-IN', 
                       message=f'आपका बजट {budget} रुपये है। बहुत अच्छे। आप किस स्थान पर संपत्ति ढूंढ रहे हैं?')
        response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपकी बात समझ नहीं आई। कृपया अपना पसंदीदा स्थान बताएं।')
        response.redirect(f'/twilio/gather_location?lead_id={lead_id}')
    else:
        response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपका बजट समझ नहीं आया। कृपया अंकों में बताएं।')
        response.redirect(f'/twilio/gather_budget?lead_id={lead_id}') # Try again

    return str(response)

# Gather location response and end call
@app.route('/twilio/gather_location', methods=['POST'])
def twilio_gather_location():
    lead_id = request.args.get('lead_id')
    speech_result = request.form.get('SpeechResult', '').lower()
    response = VoiceResponse()
    
    call_sid = request.form.get('CallSid')
    
    # Update transcription in DB
    current_call = query_db("SELECT transcription FROM calls WHERE twilio_call_sid = ?", (call_sid,), one=True)
    new_transcription = (current_call['transcription'] or '') + f"\nBot: आप किस स्थान पर संपत्ति ढूंढ रहे हैं?\nUser: {speech_result}"
    execute_db("UPDATE calls SET transcription = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (new_transcription, call_sid))

    location = speech_result # For MVP, take the entire speech result as location
    if location:
        execute_db("UPDATE calls SET location = ?, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?", (location, call_sid))
        response.say(voice='Polly.Aditi', language='hi-IN', 
                   message=f'धन्यवाद! हमने आपकी जानकारी नोट कर ली है। हमारी टीम जल्द ही आपसे संपर्क करेगी। अलविदा!')
    else:
        response.say(voice='Polly.Aditi', language='hi-IN', message='मुझे आपका पसंदीदा स्थान समझ नहीं आया।')
        response.say(voice='Polly.Aditi', language='hi-IN', message='कोई बात नहीं। हमारी टीम जल्द ही आपसे संपर्क करेगी। अलविदा!')

    response.hangup()
    return str(response)

# Twilio status callback for call events
@app.route('/twilio/status_callback', methods=['POST'])
def twilio_status_callback():
    call_sid = request.form.get('CallSid')
    call_status = request.form.get('CallStatus')
    recording_url = request.form.get('RecordingUrl')
    
    app.logger.info(f"Call SID: {call_sid}, Status: {call_status}, Recording URL: {recording_url}")

    update_data = {'status': call_status}
    if recording_url:
        update_data['recording_url'] = recording_url
    
    set_clauses = ', '.join([f"{key} = ?" for key in update_data.keys()])
    execute_db(
        f"UPDATE calls SET {set_clauses}, updated_at = CURRENT_TIMESTAMP WHERE twilio_call_sid = ?",
        tuple(update_data.values()) + (call_sid,)
    )

    return '', 200

if __name__ == '__main__':
    # For local development, ensure GOOGLE_APPLICATION_CREDENTIALS is set
    # and run ngrok to expose your Flask app:
    # ngrok http 5000
    # Then update NGROK_BASE_URL in config.py or as an environment variable.
    app.run(debug=True)
