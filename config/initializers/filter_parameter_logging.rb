# Be sure to restart your server when you modify this file.

# Configure sensitive parameters which will be filtered from the log file.
Rails.application.config.filter_parameters += [
  :endpoint_url, :image_base64, :imageBase64, :photo_signature, /\Aevent\z/i,
  :reporter_id, :actor_id, :member_ids, :assignee_ids, :note, :description,
  :announcement_note, :private_metadata, :response_url,
  :payload, # Slack's JSON string can contain a nested response URL.
  /\Acode\z/i, /\Areason\z/i, :renewal_reason_description, :renewalReasonDescription, :payment_method_id, :paymentMethodId,
  :password,
  :password_confirmation,
  :secret,
  :secret_key_base,
  :token,
  :card_uid,
  :api_key,
  :client_secret,
  :private_key,
  :otp_secret,
  :otp_secret_encrypted,
  :bt_signature,
  :bt_payload
]
