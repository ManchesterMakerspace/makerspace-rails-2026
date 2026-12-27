require 'swagger_helper'

RSpec.describe 'System configuration', type: :request do
  include PortalGiftHelpers
  let(:member) { create(:member, :admin, :current) }
  before do
    ActiveJob::Base.queue_adapter = :test
    allow(Service::SlackChannelCache).to receive(:status).and_return({})
    allow(Service::AuditLogger).to receive(:log)
    allow_any_instance_of(Admin::SystemConfigsController).to receive(:slack_alert)
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_TICKETS_CHANNEL').and_return(nil)
    sign_in member
  end

  path '/admin/system_configs' do
    get 'Read portal configuration (admin or board)' do
      tags 'System configuration'
      security [sessionAuth: []]
      produces 'application/json'
      response '200', 'Configuration including the effective open-ticket limit' do
        schema type: :object, required: %w[flags jobs slack volunteer totp security reservation job_schedule], properties: {
          gift_certificate_authorized_by: { type: :string, maxLength: 80 },
          member_orientation_url: { type: :string, nullable: true, format: :uri },
          checkout: { type: :object, properties: { checkout_expiration_notice_days: { type: :integer, minimum: 4, default: 14 }, can_manage: { type: :boolean } } },
          flags: { type: :object, required: SystemConfig::GIFT_CERTIFICATE_FLAGS, properties: {
            gift_certificate_purchase_enabled: { type: :boolean, default: false, description: 'Allow eligible members to buy portal gifts. Admins and Board members are exempt.' },
            gift_certificate_redemption_enabled: { type: :boolean, default: false, description: 'Allow signup and self-service gift claims. Admins and Board members are exempt.' }
          } },
          jobs: { type: :array, items: { type: :object, properties: { snapshot_at: { type: :string, nullable: true }, refresh_error: { type: :string, nullable: true } } } },
          slack: { type: :object, required: %w[slack_channel_rm slack_channel_admin slack_channel_tickets], properties: {
            slack_channel_upcoming_events: { type: :string, default: 'upcoming-events', description: 'Eventbrite announcement channel. Unset or blank uses upcoming-events. Existing messages retain their saved channel.' },
            slack_channel_membership: { type: :string, default: 'membership', description: 'Open channel for the weekly renewal list (names and dates only). Unset or blank uses membership.' },
            slack_channel_rm: { type: :string, default: 'resource_managers', description: 'Resource Managers channel. Unset or blank values use resource_managers. Membership and billing notices use slack_channel_admin instead.' },
            slack_channel_admin: { type: :string, default: 'members_relations', description: 'Members Relations channel, stored under the legacy slack_channel_admin key. Unset or blank values use members_relations.' },
            slack_channel_tickets: { type: :string, description: 'Effective ticket announcement channel. Saved override (including blank) takes precedence over SLACK_TICKETS_CHANNEL; no default channel. Blank disables central publication.' }
          } }, volunteer: { type: :object, required: ['ticket_bounty_max_credit'], properties: {
            ticket_bounty_max_credit: { type: :string, default: '2.0', description: 'Maximum credits for creating a bounty from a repair ticket. Finite number at least 0.5; changes are audited.' }
          } }, totp: { type: :object },
          reservation: { type: :object }, job_schedule: { type: :object },
          reminders: { type: :object, required: %w[fob_reminder_days signup_reminder_days], properties: {
            fob_reminder_days: { type: :string, default: '7', description: 'Days after a member\'s first payment before the "come get your key fob" email goes out (7 sends it on day 8). Whole number 1 to 14. A second reminder follows 14 days later, and nothing is sent after 30 days. Switch it on with the fob_reminder_enabled flag.' },
            signup_reminder_days: { type: :string, default: '7', description: 'Days after signup before the "finish joining" email goes out to pending members (7 sends it on day 8). Whole number 1 to 14. A second reminder follows 14 days later, and nothing is sent after 30 days. Switch it on with the signup_reminder_enabled flag.' }
          } },
          security: { type: :object, required: %w[ticket_open_limit devise_timeout_minutes], properties: {
            ticket_open_limit: { type: :integer, minimum: 1, default: 10, description: 'Maximum nonterminal reports per reporter; current admin/board reporters are exempt. Only admins can change this setting.' },
            devise_timeout_minutes: { type: :string }
          } }
        }
        run_test! { |response| expect(JSON.parse(response.body).dig('security', 'ticket_open_limit')).to eq(10) }
        context 'with no gift settings' do
          run_test! do |response|
            expect(response.parsed_body.fetch('flags')).to include(
              'gift_certificate_purchase_enabled' => false, 'gift_certificate_redemption_enabled' => false)
          end
        end
        context 'with default staff channels' do
          run_test! do |response|
            expect(JSON.parse(response.body).fetch('slack')).to include(
              'slack_channel_rm' => 'resource_managers', 'slack_channel_admin' => 'members_relations',
              'slack_channel_upcoming_events' => 'upcoming-events', 'slack_channel_membership' => 'membership')
          end
        end
        context 'reservation announcement job' do
          run_test! do |response|
            expect(JSON.parse(response.body).fetch('jobs').map { |job| job['key'] })
              .to include('reservation_slack_announcements')
          end
        end
        context 'with independently configured staff channels' do
          before do
            SystemConfig.set('slack_channel_rm', 'CRESOURCE')
            SystemConfig.set('slack_channel_admin', 'CMEMBERS')
          end
          run_test! do |response|
            expect(JSON.parse(response.body).fetch('slack')).to include(
              'slack_channel_rm' => 'CRESOURCE', 'slack_channel_admin' => 'CMEMBERS')
          end
        end
        context 'with blank staff channel settings' do
          before do
            SystemConfig.set('slack_channel_rm', '')
            SystemConfig.set('slack_channel_admin', '')
          end
          run_test! do |response|
            expect(JSON.parse(response.body).fetch('slack')).to include(
              'slack_channel_rm' => 'resource_managers', 'slack_channel_admin' => 'members_relations')
          end
        end
        context 'without a ticket channel' do
          run_test! { |response| expect(JSON.parse(response.body).dig('slack', 'slack_channel_tickets')).to eq('') }
        end
        context 'with an environment ticket channel' do
          before { allow(ENV).to receive(:[]).with('SLACK_TICKETS_CHANNEL').and_return('C1234567890') }
          run_test! { |response| expect(JSON.parse(response.body).dig('slack', 'slack_channel_tickets')).to eq('C1234567890') }
          context 'with a blank saved override' do
            before { SystemConfig.set('slack_channel_tickets', '') }
            run_test! { |response| expect(JSON.parse(response.body).dig('slack', 'slack_channel_tickets')).to eq('') }
          end
        end
        context 'with a configured cap' do
          before { SystemConfig.set('ticket_open_limit', '12') }
          run_test! { |response| expect(JSON.parse(response.body).dig('security', 'ticket_open_limit')).to eq(12) }
        end
        context 'weekly membership report' do
          run_test! do |response|
            body = JSON.parse(response.body)
            expect(body.fetch('flags')).to include('weekly_membership_report_enabled' => false, 'weekly_usage_report_enabled' => false)
            expect(body.fetch('jobs').map { |job| job['key'] }).to include('weekly_membership_report', 'weekly_usage_report')
          end
        end
        context 'member reminder settings' do
          run_test! do |response|
            body = JSON.parse(response.body)
            expect(body.fetch('reminders')).to eq('fob_reminder_days' => '7', 'signup_reminder_days' => '7')
            expect(body.fetch('flags')).to include('fob_reminder_enabled' => false, 'signup_reminder_enabled' => false)
          end
          context 'with saved values and the reminders switched on' do
            before do
              SystemConfig.set(SystemConfig::FOB_REMINDER_DAYS, '10')
              SystemConfig.set(SystemConfig::FOB_REMINDER_ENABLED, 'true')
            end
            run_test! do |response|
              body = JSON.parse(response.body)
              expect(body.dig('reminders', 'fob_reminder_days')).to eq('10')
              expect(body.dig('flags', 'fob_reminder_enabled')).to eq(true)
            end
          end
          context 'with a stored value that is out of range' do
            before { SystemConfig.set(SystemConfig::SIGNUP_REMINDER_DAYS, '40') }
            run_test! { |response| expect(JSON.parse(response.body).dig('reminders', 'signup_reminder_days')).to eq('7') }
          end
        end
      end
    end
  end

  path '/admin/system_configs/gift_certificate_readiness' do
    get 'Check gift setup and member switches, including when the feature is disabled' do
      tags 'System configuration'
      operationId 'giftCertificateReadiness'
      security [sessionAuth: []]
      produces 'application/json'
      response '200', 'Private configuration status for admins and Board members' do
        action = { type: :object, additionalProperties: false, required: %w[enabled blockers], properties: {
          enabled: { type: :boolean, description: 'Saved member setting, independent of configuration.' },
          blockers: { type: :array, items: { type: :string },
            description: 'Key warnings distinguish missing, malformed and identical keys without exposing their values.' }
        } }
        schema type: :object, additionalProperties: false,
          required: %w[deploymentEnabled salesPaused fullyConfigured checkFailed purchase redemption plans], properties: {
            deploymentEnabled: { type: :boolean }, salesPaused: { type: :boolean },
            fullyConfigured: { type: :boolean }, checkFailed: { type: :boolean },
            purchase: action, redemption: action,
            plans: { type: :array, items: { type: :object, additionalProperties: false,
              required: %w[months variable value source available], properties: {
                months: { type: :integer, enum: [1, 3] },
                variable: { type: :string, enum: %w[GIFT_CERTIFICATE_PLAN_1 GIFT_CERTIFICATE_PLAN_3] },
                value: { type: :string }, source: { type: :string, enum: %w[default override] },
                available: { type: :boolean }
              } } }
          }
        before do
          allow(GiftCertificate).to receive(:enabled?).and_return(false)
          expect(Service::BraintreeGateway).not_to receive(:connect_gateway)
        end
        %w[admin board_member].each do |role|
          context role do
            let(:member) { create(:member, :current, role: role) }
            run_test! do |res|
              expect(res.headers['Cache-Control']).to eq('private, no-store')
              expect(res.parsed_body['fullyConfigured']).to be(false)
              expect(res.parsed_body.dig('purchase', 'blockers').join).to include('GIFT_CERTIFICATES_ENABLED')
            end
          end
        end
      end
      response '401', 'Sign in required' do
        before { sign_out member }
        run_test!
      end
      response '403', 'Staff access required' do
        %w[resource_manager member].each do |role|
          context role do
            let(:member) { create(:member, :current, role: role) }
            run_test! { |res| expect(res.body).not_to include('GIFT_CERTIFICATE_PLAN_1') }
          end
        end
      end
    end
  end

  path '/admin/system_configs/update_flag' do
    put 'Change a portal flag. Only admins can change gift certificate flags.' do
      tags 'System configuration'
      security [sessionAuth: []]
      consumes 'application/json'
      produces 'application/json'
      flag_schema = { type: :object, required: %w[key value], properties: {
        key: { type: :string, enum: Admin::SystemConfigsController::FLAG_KEYS },
        value: { oneOf: [{ type: :boolean }, { type: :string, enum: %w[true false] }] }
      } }
      parameter name: :flag, in: :body, schema: flag_schema
      let(:flag) { { key: 'gift_certificate_purchase_enabled', value: 'true' } }
      response '200', 'Flag saved and audited' do
        before do
          enable_portal_gifts
          SystemConfig.in(key: SystemConfig::GIFT_CERTIFICATE_FLAGS).delete_all
          create(:invoice_option, plan_id: 'membership-one-month-recurring', quantity: 1, amount: 65)
        end
        schema flag_schema
        context 'purchase only' do
          run_test! do
            expect(SystemConfig.enabled?(flag[:key])).to be(true)
            expect(SystemConfig.enabled?('gift_certificate_redemption_enabled')).to be(false)
            expect(Service::AuditLogger).to have_received(:log).with(hash_including(
              event_type: 'portal_setting_changed', field_changes: { flag[:key] => %w[false true] }))
          end
        end
        context 'redemption only' do
          let(:flag) { { key: 'gift_certificate_redemption_enabled', value: true } }
          run_test! do
            expect(SystemConfig.enabled?(flag[:key])).to be(true)
            expect(SystemConfig.enabled?('gift_certificate_purchase_enabled')).to be(false)
          end
        end
      end
      response '401', 'Sign in required' do
        before { sign_out member }
        run_test! { expect(SystemConfig.get(flag[:key])).to be_nil }
      end
      response '403', 'Admin access required to change gift flags' do
        %w[board_member resource_manager member].each do |role|
          context role do
            let(:member) { create(:member, :current, role: role) }
            run_test! { expect(SystemConfig.get(flag[:key])).to be_nil }
          end
        end
      end
      response '422', 'Unknown flag, invalid value or blocked gift action' do
        schema type: :object, required: %w[error], properties: { error: { type: :string } }
        context 'invalid switch value' do
          let(:flag) { { key: 'gift_certificate_redemption_enabled', value: 'maybe' } }
          run_test! { expect(SystemConfig.get(flag[:key])).to be_nil }
        end
        context 'deployment disabled' do
          before { allow(GiftCertificate).to receive(:enabled?).and_return(false) }
          run_test! do |res|
            expect(res.parsed_body['error']).to include('GIFT_CERTIFICATES_ENABLED')
            expect(SystemConfig.get(flag[:key])).to be_nil
          end
        end
      end
    end
  end

  path '/admin/system_configs/update_setting' do
    put 'Update a string setting; member_orientation_url, ticket_open_limit and checkout_expiration_notice_days require an admin' do
      tags 'System configuration'
      security [sessionAuth: []]
      consumes 'application/json'
      produces 'application/json'
      parameter name: :setting, in: :body, schema: {
        type: :object, required: %w[key value], properties: {
          key: { type: :string, enum: Admin::SystemConfigsController::SETTING_KEYS },
          value: { type: :string, description: 'String setting value. Admins may set gift_certificate_authorized_by to one printable line of up to 80 characters. Blank restores Manchester Makerspace. member_orientation_url accepts HTTP or HTTPS without credentials. Blank restores MEMBER_ORIENTATION_URL and returns the effective URL or an empty string. checkout_expiration_notice_days requires an integer >=4 (default 14). slack_channel_rm controls Resource Managers; slack_channel_admin controls Members Relations. Blank staff channel values use their defaults. For ticket_open_limit, use a positive integer such as "10"; zero, negatives, and fractions are rejected.' }
        },
        oneOf: [
          { properties: { key: { enum: ['ticket_open_limit'] }, value: { type: :string, pattern: '^[1-9][0-9]*$' } } },
          { properties: { key: { enum: Admin::SystemConfigsController::SETTING_KEYS - ['ticket_open_limit'] } } }
        ]
      }
      let(:setting) { { key: 'ticket_open_limit', value: '12' } }
      response '200', 'Saved setting as a string' do
        schema type: :object, required: %w[key value], properties: { key: { type: :string }, value: { type: :string } }
        context 'gift certificate authorization' do
          let(:setting) { { key: 'gift_certificate_authorized_by', value: 'A. Example, President' } }
          run_test! { expect(SystemConfig.gift_certificate_authorized_by).to eq(setting[:value]) }

          context 'clear override' do
            let(:setting) { { key: 'gift_certificate_authorized_by', value: '' } }
            run_test! { |res| expect(res.parsed_body['value']).to eq('Manchester Makerspace') }
          end
        end

        context 'member orientation override' do
          let(:setting) { { key: 'member_orientation_url', value: 'https://example.org/start' } }
          before { allow(ENV).to receive(:[]).with('MEMBER_ORIENTATION_URL').and_return('https://example.org/default') }
          run_test! { expect(SystemConfig.member_orientation_url).to eq(setting[:value]) }

          context 'when cleared' do
            let(:setting) { { key: 'member_orientation_url', value: ' ' } }
            before { SystemConfig.set('member_orientation_url', 'https://example.org/start') }
            run_test! { |response| expect(response.parsed_body['value']).to eq('https://example.org/default') }
          end
        end
        context 'upcoming event channel' do
          let(:setting) { { key: 'slack_channel_upcoming_events', value: '#classes' } }
          run_test! do |response|
            expect(JSON.parse(response.body)).to include('key' => 'slack_channel_upcoming_events', 'value' => '#classes')
          end
        end
        context 'membership channel for the weekly renewal list' do
          let(:setting) { { key: 'slack_channel_membership', value: 'C0123456789' } }
          before { allow(Service::SlackChannelCache).to receive(:lookup) }
          run_test! { expect(Service::SlackConnector.membership_channel).to eq('C0123456789') }
        end
        context 'open ticket limit' do
          run_test! do |response|
            expect(JSON.parse(response.body)).to include('key' => 'ticket_open_limit', 'value' => '12')
            expect(SystemConfig.get('ticket_open_limit')).to eq('12')
          end
        end
        context 'ticket announcement channel override' do
          let(:setting) { { key: 'slack_channel_tickets', value: 'C9876543210' } }
          before { allow(Service::SlackChannelCache).to receive(:lookup) }
          run_test! do
            expect(SystemConfig.slack_tickets_channel).to eq('C9876543210')
            expect(Service::AuditLogger).to have_received(:log).with(hash_including(actor: member, field_changes: { 'slack_channel_tickets' => ['', 'C9876543210'] }))
          end
          context 'explicitly disabling the environment channel' do
            let(:setting) { { key: 'slack_channel_tickets', value: '  ' } }
            before { allow(ENV).to receive(:[]).with('SLACK_TICKETS_CHANNEL').and_return('C1234567890') }
            run_test! { expect(SystemConfig.slack_tickets_channel).to eq('') }
          end
        end
        context 'member reminder days' do
          let(:setting) { { key: 'fob_reminder_days', value: '10' } }
          run_test! do
            expect(SystemConfig.get('fob_reminder_days')).to eq('10')
            expect(Service::AuditLogger).to have_received(:log).with(hash_including(field_changes: { 'fob_reminder_days' => ['', '10'] }))
          end
        end
        context 'Slack conflict scan size' do
          let(:setting) { { key: 'slack_conflict_scan_size', value: '50' } }
          before { allow(Service::SlackUserSync).to receive(:clear_live_conflicts_cache) }
          run_test! do
            expect(SystemConfig.slack_conflict_scan_size).to eq(50)
            expect(Service::SlackUserSync).to have_received(:clear_live_conflicts_cache)
            expect(Service::AuditLogger).to have_received(:log).with(hash_including(field_changes: { 'slack_conflict_scan_size' => ['', '50'] }))
          end
        end
        context 'ticket bounty credit maximum' do
          let(:setting) { { key: 'ticket_bounty_max_credit', value: '15' } }
          before do
            allow(Service::AuditLogger).to receive(:log).and_call_original
            allow(Service::SlackConnector).to receive(:send_slack_message)
          end
          run_test! do
            expect(SystemConfig.get('ticket_bounty_max_credit')).to eq('15')
            expect(Service::AuditLogger).to have_received(:log).with(hash_including(actor: member, field_changes: { 'ticket_bounty_max_credit' => ['', '15'] }))
            expect(AuditLog.where(event_type: 'portal_setting_changed').first.field_changes['ticket_bounty_max_credit']).to eq(['', '15'])
          end
        end
      end
      response '422', 'Invalid setting value' do
        let(:setting) { { key: 'ticket_open_limit', value: '0' } }
        run_test! { expect(SystemConfig.get('ticket_open_limit')).to be_nil }
        ['x' * 81, "Line\nBreak", "Invalid\u0000", '⚙'].each do |invalid|
          context "invalid certificate signer #{invalid.inspect}" do
            let(:setting) { { key: 'gift_certificate_authorized_by', value: invalid } }
            run_test! { expect(SystemConfig.get('gift_certificate_authorized_by')).to be_nil }
          end
        end
        context 'invalid ticket bounty maximum' do
          let(:setting) { { key: 'ticket_bounty_max_credit', value: 'NaN' } }
          run_test! { expect(SystemConfig.get('ticket_bounty_max_credit')).to be_nil }
        end
        %w[9 501 0 -1 2.5 abc].each do |bad_size|
          context "Slack conflict scan size of #{bad_size.inspect}" do
            let(:setting) { { key: 'slack_conflict_scan_size', value: bad_size } }
            run_test! do |response|
              expect(SystemConfig.get('slack_conflict_scan_size')).to be_nil
              expect(JSON.parse(response.body)['error']).to match(/10 to 500/)
            end
          end
        end
        %w[javascript:alert(1) /relative https://user@example.org https://example.org/a|b].each do |url|
          context "invalid orientation URL #{url}" do
            let(:setting) { { key: 'member_orientation_url', value: url } }
            run_test! { expect(SystemConfig.get('member_orientation_url')).to be_nil }
          end
        end
        %w[0 15 -1 3.5 abc].each do |bad_days|
          context "reminder days of #{bad_days.inspect}" do
            let(:setting) { { key: 'signup_reminder_days', value: bad_days } }
            run_test! do |response|
              expect(SystemConfig.get('signup_reminder_days')).to be_nil
              expect(JSON.parse(response.body)['error']).to match(/1 to 14/)
            end
          end
        end
      end
      response '403', 'Only admins may change ticket_open_limit or member_orientation_url' do
        let(:member) { create(:member, :current, role: 'board_member') }
        run_test! { expect(SystemConfig.get('ticket_open_limit')).to be_nil }
        context 'gift certificate signer' do
          let(:setting) { { key: 'gift_certificate_authorized_by', value: 'Board' } }
          run_test! { expect(SystemConfig.get('gift_certificate_authorized_by')).to be_nil }
        end
        context 'member orientation' do
          let(:setting) { { key: 'member_orientation_url', value: 'https://example.org/start' } }
          run_test! { expect(SystemConfig.get('member_orientation_url')).to be_nil }
        end
      end
    end
  end
end
