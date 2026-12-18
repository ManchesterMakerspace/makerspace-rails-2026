require 'rails_helper'

RSpec.describe 'Client runtime configuration', type: :request do
  describe 'portal appearance before sign-in' do
    before do
      allow(ENV).to receive(:[]).and_call_original
      allow(ENV).to receive(:[]).with('BGCOLOR').and_return(color)
    end

    let(:color) { '#663399' }

    it 'shares only the computed hue between the HTML shell and config' do
      get '/'
      expect(response).to have_http_status(:ok)
      html = Nokogiri::HTML(response.body)
      expect(html.at_css('html')['lang']).to eq('en')
      expect(html.at_css('meta[charset]')['charset']).to eq('utf-8')
      expect(html.at_css('body[bgcolor]')).to be_nil
      expect(html.at_css('meta[name="background-hue"]')['content']).to eq('270')
      expect(html.at_css('script#portal-appearance')['nonce']).to be_present
      expect(html.css('head script, head link[rel="stylesheet"]').first['id']).to eq('portal-appearance')
      expect(response.body).not_to include(color)

      get '/api/config', as: :json
      expect(response.parsed_body['background_hue']).to eq(270)
      expect(response.body).not_to include(color)
    end

    [nil, '#aaaaaa', 'invalid-background-color'].each do |value|
      context "with #{value.inspect} as the deployment color" do
        let(:color) { value }

        it 'omits the hue in both responses' do
          get '/'
          expect(response).to have_http_status(:ok)
          expect(Nokogiri::HTML(response.body).at_css('meta[name="background-hue"], body[bgcolor]')).to be_nil

          get '/api/config', as: :json
          expect(response).to have_http_status(:ok)
          expect(response.parsed_body).not_to have_key('background_hue')
        end
      end
    end
  end

  describe 'GET /api/config' do
    before do
      allow(ENV).to receive(:[]).and_call_original
    end

    it 'exposes the effective task creation credit limit as a public number' do
      allow(VolunteerTask).to receive(:max_credit_value).and_return(1.5)
      get '/api/config', as: :json
      expect(response).to have_http_status(:ok)
      expect(response.parsed_body['volunteer_task_max_credit']).to eq(1.5)
    end

    it 'includes the Turnstile site key when configured' do
      allow(ENV).to receive(:[]).with('TURNSTILE_SITE_KEY').and_return('  public-site-key  ')

      get '/api/config', as: :json

      expect(response).to have_http_status(:ok)
      expect(JSON.parse(response.body)['turnstile_site_key']).to eq('public-site-key')
    end

    it 'omits the Turnstile site key when the environment variable is absent' do
      allow(ENV).to receive(:[]).with('TURNSTILE_SITE_KEY').and_return(nil)

      get '/api/config', as: :json

      expect(response).to have_http_status(:ok)
      expect(JSON.parse(response.body)).not_to have_key('turnstile_site_key')
    end

    it 'omits the Turnstile site key when the environment variable is blank' do
      allow(ENV).to receive(:[]).with('TURNSTILE_SITE_KEY').and_return('  ')

      get '/api/config', as: :json

      expect(response).to have_http_status(:ok)
      expect(JSON.parse(response.body)).not_to have_key('turnstile_site_key')
    end
  end
end
