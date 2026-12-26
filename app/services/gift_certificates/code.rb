require 'securerandom'

module GiftCertificates
  module Code
    module_function

    def generate
      payload = SecureRandom.random_number(10**13).to_s.rjust(13, '0')
      payload + check_digit(payload)
    end

    def valid?(code)
      code.is_a?(String) && code.match?(/\A[0-9]{14}\z/) && check_digit(code[0, 13]) == code[-1]
    end

    def check_digit(payload)
      sum = payload.each_char.with_index.sum do |digit, index|
        value = digit.to_i * (index.even? ? 2 : 1)
        value > 9 ? value - 9 : value
      end
      ((10 - sum % 10) % 10).to_s
    end

    def digest(value)
      OpenSSL::HMAC.hexdigest('SHA256', key('LOOKUP'), value)
    end

    def protect(code)
      { code_digest: digest(code), code_suffix_digest: digest("suffix:#{code.last(5)}"),
        encrypted_code: 'v1.' + cipher.encrypt_and_sign(code) }
    end

    def reveal(gift)
      version, encrypted = gift.encrypted_code.split('.', 2)
      raise ArgumentError, 'Unknown certificate key version' unless version == 'v1'
      code = cipher.decrypt_and_verify(encrypted)
      raise ArgumentError, 'Certificate mismatch' unless valid?(code) && digest(code) == gift.code_digest
      code
    end

    def key(name)
      bytes = Base64.strict_decode64(ENV.fetch("GIFT_CERTIFICATE_#{name}_KEY"))
      raise ArgumentError, 'Invalid gift certificate key length' unless bytes.bytesize == 32
      bytes
    end

    def cipher
      material = key('ENCRYPTION')
      raise ArgumentError, 'Independent gift certificate keys required' if material == key('LOOKUP')
      ActiveSupport::MessageEncryptor.new(material, cipher: 'aes-256-gcm', serializer: JSON)
    end
  end
end
