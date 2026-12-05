require 'swagger_helper'

RSpec.describe 'Staff calendar', type: :request do
  let(:staff) { create(:member, role: 'resource_manager') }
  let(:calendar) { 'staff@example.test' }
  let(:timing) { { localStart: '2027-04-12T12:00', duration: 2, requestId: SecureRandom.uuid } }
  before do
    allow(GoogleEvent).to receive(:calendar_id).and_return(calendar)
    allow(Service::MemberProvisioning).to receive(:invite_slack)
  end
  event_schema = { type: :object, required: %w[id source sources], properties: {
    id: { type: :string }, source: { type: :string, enum: %w[Google Eventbrite] }, sources: { type: :array, items: { type: :string } },
    **%i[name summary venueLabel publicUrl startsAt endsAt timezone dateStart dateEnd status visibility editId creatorId creatorName etag shopId portalState].index_with { { type: :string, nullable: true } }
  } }
  mutation = { type: :object, required: %w[event conflicts], properties: { event: event_schema,
    conflicts: { type: :array, items: { type: :object, properties: %i[source name startsAt endsAt location].index_with { { type: :string, nullable: true } } } } } }
  input = { type: :object, required: %w[localStart duration], properties: {
    localStart: { type: :string, description: 'Eastern YYYY-MM-DDTHH:mm' }, duration: { type: :integer, minimum: 1, maximum: 24 },
    utcOffset: { type: :integer, description: 'Seconds east of UTC for ambiguous Eastern wall times' },
    **%i[requestId name summary venueLabel shopId visibility etag].index_with { { type: :string } }
  } }

  path '/admin/staff_events' do
    get 'Browse stored staff occurrences, combining linked records before pagination' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      %i[google eventbrite exclude_open_house].each { |k| parameter name: k, in: :query, required: false, schema: { type: :boolean } }
      description 'Hides occurrences marked silent reminder on either linked venue before counting and paging, regardless of the selected sources.'
      %i[search organization_id status from_date to_date pageNum].each { |k| parameter name: k, in: :query, required: false, schema: { type: :string } }
      response '200', 'Chronological 50-row page, inclusive Eastern date filters' do
        header 'total-items', schema: { type: :integer }
        schema type: :array, items: event_schema
        before { sign_in staff }
        run_test!
      end
      response '400', 'Invalid date range' do
        let(:to_date) { 'invalid' }
        before { sign_in staff }
        run_test!
      end
      response '403', 'Staff role required' do
        before { sign_in create(:member) }
        run_test!
      end
      response '401', 'Sign in required' do
        run_test!
      end
    end
  end

  path '/admin/staff_events/{source}/{id}' do
    get 'Read source-specific staff event details' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      parameter name: :source, in: :path, schema: { type: :string, enum: %w[Google Eventbrite] }
      parameter name: :id, in: :path, schema: { type: :string }
      parameter name: :combined, in: :query, required: false, schema: { type: :boolean }
      let(:source) { 'Google' }
      let(:id) { GoogleEvent.create!(calendar_id: calendar, google_event_id: 'occurrence').id.to_s }
      before { sign_in staff }
      response '200', 'Event and available creator or ticket details' do
        schema event_schema
        run_test!
      end
      response '404', 'Unknown or silent occurrence' do
        let(:id) { BSON::ObjectId.new.to_s }
        run_test!
      end
    end
  end

  path '/admin/staff_events/drafts' do
    get 'List own resumable holds and available shops' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      response '200', 'Draft editor options' do
        schema type: :object, properties: { enabled: { type: :boolean }, drafts: { type: :array, items: event_schema },
          shops: { type: :array, items: { type: :object, properties: { id: { type: :string }, name: { type: :string } } } } }
        before { sign_in staff }
        run_test!
      end
    end
    post 'Create a private busy hold using a stable requestId' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      consumes 'application/json'
      parameter name: :body, in: :body, schema: input.merge(required: %w[requestId localStart duration])
      let(:body) { timing }
      response '200', 'Creator-owned draft and advisory overlaps', requires_transactions: true do
        schema mutation
        before do
          sign_in staff
          client = instance_double(Google::Apis::CalendarV3::CalendarService)
          allow(Service::GoogleWorkspace).to receive(:calendar).and_return(client)
          allow(client).to receive(:insert_event) { |_, event, **| event.tap { |e| e.etag = 'v1' } }
        end
        run_test!
      end
      response '403', 'Staff role required' do
        before { sign_in create(:member) }
        run_test!
      end
      response '422', 'Invalid time, duration, request ID or configuration' do
        before { sign_in staff }
        let(:body) { timing.merge(duration: 0) }
        run_test!
      end
    end
  end

  path '/admin/staff_events/{id}/{operation}' do
    parameter name: :id, in: :path, schema: { type: :string }
    let(:row) { GoogleEvent.create!(calendar_id: calendar, google_event_id: 'test', creator_id: staff.id, portal_state: 'draft') }
    let(:id) { row.id.to_s }
    patch 'Move a hold, publish it or edit a portal-created event' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      consumes 'application/json'
      parameter name: :operation, in: :path, schema: { type: :string, enum: %w[hold publish edit] }
      parameter name: :body, in: :body, schema: input, description: 'Publish and edit require name, summary and venueLabel. Editing also requires etag and visibility.'
      let(:operation) { 'publish' }
      let(:body) { timing.merge(name: 'Class', summary: 'Workshop', venueLabel: 'Studio') }
      response '200', 'Updated Google event and scheduling advisories' do
        schema mutation
        before do
          sign_in staff
          row.update!(portal_state: 'published')
          allow(Service::GoogleWorkspace).to receive(:calendar).and_return(double(get_event: nil))
        end
        run_test!
      end
      response '403', 'Only draft creator, or creator/admin for a published edit' do
        before { sign_in create(:member, role: 'board_member') }
        run_test!
      end
      response '409', 'Event identity or version changed' do
        before do
          sign_in staff
          allow(Service::GoogleWorkspace).to receive(:calendar).and_return(double(get_event: nil))
        end
        run_test!
      end
      response '503', 'Local storage unavailable; retry the operation' do
        before do
          sign_in staff
          allow_any_instance_of(EventsCalendar::Drafts).to receive(:change).and_raise(Mongo::Error.new('storage unavailable'))
        end
        run_test!
      end
      response '502', 'Google request failed' do
        before do
          sign_in staff
          allow(Service::GoogleWorkspace).to receive(:calendar).and_raise(Google::Apis::ServerError.new('unavailable'))
        end
        run_test!
      end
    end
    delete 'Cancel a private draft or delete a portal-created event' do
      tags 'Staff events'
      security [sessionAuth: []]
      produces 'application/json'
      consumes 'application/json'
      parameter name: :operation, in: :path, schema: { type: :string, enum: %w[cancel delete] }
      parameter name: :body, in: :body, required: false, schema: { type: :object, properties: { etag: { type: :string } } }
      let(:operation) { 'cancel' }
      let(:body) { {} }
      response '204', 'Google deletion or absence confirmed', requires_transactions: true do
        before do
          sign_in staff
          allow(Service::GoogleWorkspace).to receive(:calendar).and_return(double(get_event: nil))
        end
        run_test!
      end
      response '403', 'Ownership required' do
        before { sign_in create(:member, role: 'resource_manager') }
        run_test!
      end
    end
  end
end
