require 'swagger_helper'

RSpec.describe 'Public Eventbrite events', type: :request do
  path '/eventbrite/events' do
    get 'Lists upcoming and ongoing public Eventbrite and Google occurrences', operation: { servers: [{ url: '/' }] } do
      tags 'Eventbrite'
      operationId 'listPublicEventbriteEvents'
      security []
      produces 'application/json'
      description 'Use HTML (default), JSON or XML. Includes Open House, listed valid unrestricted Eventbrite occurrences in allowed organizations, and confirmed public or default-visibility Google occurrences from the configured calendar. A linked occurrence uses Eventbrite details and inventory. A whole venue label of silent reminder on either copy hides the occurrence, ignoring case and surrounding whitespace. Results are chronological. The source identifies the populated provider ID. Google-only rows have null ticket inventory.'
      parameter name: :max_days, in: :query, required: false, schema: { type: :integer, minimum: 1, default: 31 },
        description: 'Rolling window in days. Starts at the cutoff are excluded. Ongoing events are included.'
      parameter name: :min_tickets_remaining, in: :query, required: false, schema: { type: :integer, minimum: 0 },
        description: 'Inclusive minimum for Eventbrite-backed occurrences. Excludes unknown Eventbrite inventory. Google-only rows are eligible at every minimum.'
      parameter name: :name, in: :query, required: false, schema: { type: :string }, description: 'Include titles containing this literal text, ignoring case.'
      parameter name: :notname, in: :query, required: false, schema: { type: :string }, description: 'Exclude titles containing this literal text, ignoring case.'
      response '200', 'Matching public events in chronological order' do
        header 'Cache-Control', schema: { type: :string }, description: 'Public HTML is fresh for 14400 seconds. JSON and XML are fresh for 7200 seconds.'
        header 'Vary', schema: { type: :string }, description: 'Includes Accept for content negotiation.'
        fields = %w[source eventbrite_id google_event_id name starts_at ends_at timezone summary venue_label status public_url image_url tickets_remaining]
        properties = fields.index_with { { type: :string, nullable: true } }.merge(
          'source' => { type: :string, enum: %w[Eventbrite Google] }, 'starts_at' => { type: :string, format: 'date-time' },
          'ends_at' => { type: :string, format: 'date-time', nullable: true },
          'tickets_remaining' => { type: :integer, nullable: true })
        schema type: :array, items: { type: :object, additionalProperties: false, required: fields, properties: properties }
        metadata[:response][:content] = { 'text/html' => { schema: { type: :string } }, 'application/xml' => { schema: { type: :string } } }
        it 'serves a public JSON entry at the root path by content negotiation' do |example|
          allow(EventbriteIntegration::Configuration).to receive(:organization_ids).and_return(['org'])
          EventbriteEvent.create!(organization_id: 'org', eventbrite_id: 'class', name: 'Workshop', status: 'live', listed: true, starts_at: 1.day.from_now)
          allow(GoogleEvent).to receive(:calendar_id).and_return('configured')
          GoogleEvent.create!(calendar_id: 'configured', google_event_id: 'studio', name: 'Studio', status: 'confirmed',
            visibility: 'default', starts_at: 2.days.from_now)
          get '/eventbrite/events', headers: { 'Accept' => 'application/json' }
          assert_response_matches_metadata(example.metadata)
          expect(response.headers['Cache-Control']).to include('public', 'max-age=7200')
          expect(response.headers['Vary'].split(/,\s*/)).to include('Accept')
          expect(response.parsed_body.first.fetch('eventbrite_id')).to eq('class')
          expect(response.parsed_body.last).to include('source' => 'Google', 'google_event_id' => 'studio', 'eventbrite_id' => nil)
        end
      end
      response '400', 'Invalid filter' do
        header 'Cache-Control', schema: { type: :string }, description: 'Invalid filter responses use no-store.'
        schema type: :object, required: ['error'], properties: { error: { type: :string } }
        metadata[:response][:content] = { 'text/plain' => { schema: { type: :string } }, 'application/xml' => { schema: { type: :string } } }
        it 'rejects an invalid ticket minimum' do |example|
          get '/eventbrite/events.json', params: { min_tickets_remaining: '-1' }
          assert_response_matches_metadata(example.metadata)
          expect(response.headers['Cache-Control']).to include('no-store')
        end
      end
      response '406', 'Unsupported representation' do
        header 'Cache-Control', schema: { type: :string }, description: 'Unsupported representations use no-store.'
        it 'declines unsupported content negotiation without caching the response' do |example|
          get '/eventbrite/events', headers: { 'Accept' => 'application/pdf' }
          assert_response_matches_metadata(example.metadata)
          expect(response.headers['Cache-Control']).to include('no-store')
        end
      end
    end
  end
end
