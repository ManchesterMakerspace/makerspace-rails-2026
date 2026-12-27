require 'swagger_helper'

RSpec.describe 'Public runtime configuration', type: :request do
  path '/config' do
    get 'Gets safe runtime configuration before login' do
      tags 'Configuration'
      operationId 'getClientConfig'
      produces 'application/json'
      security []
      response '200', 'Public integration settings and the ordinary task creation credit maximum' do
        schema type: :object, required: %w[firebase_api_key firebase_project_id firebase_auth_domain firebase_auth_type wiki_url app_domain volunteer_task_max_credit],
          properties: {
            firebase_api_key: { type: :string }, firebase_project_id: { type: :string },
            firebase_auth_domain: { type: :string }, firebase_auth_type: { type: :string },
            wiki_url: { type: :string }, app_domain: { type: :string }, turnstile_site_key: { type: :string },
            gift_certificates_enabled: { type: :boolean, description: 'Present and true when the signed-in gift certificate screens are enabled.' },
            gift_certificate_redemption_enabled: { type: :boolean, default: false, description: 'Offer registration redemption only when enabled and ready. Omitted when the deployment disables gifts.' },
            background_hue: { type: :integer, minimum: 0, maximum: 359, description: 'Optional portal background hue in degrees. Omitted for neutral or unsupported colors.' },
            volunteer_task_max_credit: { type: :number, description: 'Effective maximum when creating an ordinary volunteer task; existing task edits and volunteer events remain uncapped.' }
          }
        before do
          allow(VolunteerTask).to receive(:max_credit_value).and_return(1.5)
          allow(ENV).to receive(:[]).and_call_original
          allow(ENV).to receive(:[]).with('BGCOLOR').and_return('#ff0000')
        end
        run_test! do |response|
          expect(response.parsed_body).to include('volunteer_task_max_credit' => 1.5, 'background_hue' => 0)
        end
        context 'when the deployment supports gifts' do
          before { allow(GiftCertificate).to receive(:enabled?).and_return(true) }
          context 'by default' do
            run_test! { |res| expect(res.parsed_body['gift_certificate_redemption_enabled']).to be(false) }
          end
          context 'when signup redemption is on' do
            before do
              GiftCertificate.create_indexes
              GiftRedemption.create_indexes
              allow(ENV).to receive(:fetch).and_call_original
              allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_LOOKUP_KEY').and_return(Base64.strict_encode64('a' * 32))
              SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED, true)
            end
            run_test! { |res| expect(res.parsed_body['gift_certificate_redemption_enabled']).to be(true) }
          end
        end
      end
    end
  end
end
