class FixSlack
  INPUT_HINTS = {
    'title' => 'Give the problem a short, descriptive title.',
    'description' => 'Describe the problem and its location. The Open Tickets canvas can show this text even on a private ticket. Text may identify you.',
    'category' => 'Choose the kind of problem, or clear a filter to include every category.',
    'shop_id' => 'Choose the workshop, No shop, or clear a filter to include all shops.',
    'tool_id' => 'Search for a catalog tool. On new reports, its shop takes precedence.',
    'uncatalogued_tool' => 'For a tool outside the catalog, enter its name instead of selecting a tool.',
    'priority' => '1 is highest. New report priorities shift your existing tickets; leave blank for no priority.',
    'i_broke_it' => 'Indicate whether you caused the damage.',
    'i_can_fix_it' => 'Indicate whether you can help repair the problem.',
    'public_read_only' => 'Public tickets and their full history are readable by active, unexpired members.',
    'mode' => 'All includes every ticket you have permission to view.',
    'statuses' => 'Select the repair states to include in the list.',
    'status' => 'Choose a repair state. Closed tickets must reopen to Open.',
    'confirmation' => 'Record whether the problem could be verified. Could not confirm requires a note.',
    'assignee_id' => 'Filter by an assignee on tickets you can view.',
    'member_ids' => 'Select active, unexpired members to assign to this ticket.',
    'sort' => 'Choose the field used to order matching tickets.',
    'direction' => 'Ascending puts smaller or older values first.',
    'note' => 'Enter at least two non-whitespace characters. Notes are shared to central Slack when configured.',
    'announcement_note' => 'This designated summary may be published to the shop or tool channel.',
    'announce_to_slack' => 'Enable persistent shop/tool announcements using the designated summary.'
  }.freeze
  class << self
    def workspace_id = ENV['SLACK_TEAM_ID'].presence || Service::SlackConnector.slack_team_id
    def workspace?(team) = team.present? && team == workspace_id
    def human_message?(message, team)
      [nil, 'file_share', 'thread_broadcast', 'me_message'].include?(message['subtype']) &&
        message.values_at('bot_id', 'bot_profile', 'app_id').none?(&:present?) &&
        message.values_at('team', 'team_id', 'user_team', 'source_team', 'author_team_id').compact.all? { |id| id == team }
    end
    def member!(payload)
      team = payload['team_id'] || payload.dig('team', 'id')
      raise Error::Forbidden.new('Slack did not identify your workspace. Run the command again.') if team.blank?
      raise Error::Forbidden.new('The portal could not verify its Slack workspace. Contact an admin.') if workspace_id.blank?
      raise Error::Forbidden.new('Run this command in the Slack workspace linked to the portal.') unless workspace?(team)
      id = payload['user_id'] || payload.dig('user', 'id')
      raise Error::Forbidden.new('Slack did not identify your account. Run the command again.') if id.blank?
      member = SlackUser.where(slack_id: id).first&.member
      raise Error::Forbidden.new('Your Slack account is not linked to a portal member. Ask an admin to check the link.') unless member
      if %w[revoked inactive suspended].include?(member.status)
        raise Error::Forbidden.new("Your membership is #{member.status}. Contact an admin about your access.")
      end
      member
    end
    def plain(text) = { type: 'plain_text', text: text.to_s.first(150) }
    def option(label, value) = { text: plain(label.to_s.first(75)), value: value.to_s }
    def text_block(text) = { type: 'section', text: { type: 'plain_text', text: text.to_s.first(2900) } }
    def note_role_inputs(member, data, optional: false)
      policy = FixTicketPolicy.new(member, FixTicket.find(data['id']))
      return [] unless policy.reporter? && policy.assigned?
      block = input('respond_as', 'Respond as:', optional: optional,
        options: [option('Assignee (shows your name)', 'assignee'), option('Reporter (anonymous)', 'reporter')])
      block[:element][:type] = 'radio_buttons'
      block[:hint] = plain('Choose how this note is attributed. Assignee shows your name; Reporter follows the ticket identity preference.')
      [block]
    end

    def input(id, label, value: nil, optional: false, options: nil, multi: false)
      element = if options
        { type: multi ? 'multi_static_select' : 'static_select', action_id: id, options: options }
      else
        { type: 'plain_text_input', action_id: id, multiline: multi }
      end
      if value.present?
        if options
          selected = options.select { |o| Array(value).map(&:to_s).include?(o[:value]) }
          element[multi ? :initial_options : :initial_option] = multi ? selected : selected.first if selected.any?
        else
          element[:initial_value] = value.to_s
        end
      end
      { type: 'input', block_id: id, label: plain(label), hint: plain(INPUT_HINTS.fetch(id, label)), optional: optional, element: element }
    end
    def external(id, label, selected: [], multi: false)
      element = { type: multi ? 'multi_external_select' : 'external_select', action_id: "fix_search_#{id}", min_query_length: 0 }
      element[multi ? :initial_options : :initial_option] = multi ? selected : selected.first if selected.any?
      { type: 'input', block_id: id, label: plain(label), hint: plain(INPUT_HINTS.fetch(id, label)), optional: true, element: element }
    end
    def options(member, payload)
      field = payload['action_id'].to_s.delete_prefix('fix_search_')
      term = Regexp.escape(payload['value'].to_s.first(100))
      rows = case field
      when 'tool_id'
        FixTicketService.catalog_tools(member).where(name: /#{term}/i).order_by(name: :asc).limit(100).map { |t| option("#{t.shop&.name}: #{t.name}", t.id) }
      when 'shop_id'
        [option('No shop', 'none')] + FixTicketService.shop_choices(member).select { |s| /#{term}/i.match?(s.name) }.first(99).map { |s| option(s.name, s.id) }
      when 'member_ids', 'assignee_id'
        data = JSON.parse(payload.dig('view', 'private_metadata') || '{}')
        if field == 'member_ids'
          ticket = FixTicket.find(data['id'])
          raise Error::Forbidden.new unless FixTicketPolicy.new(member, ticket).staff?
        end
        members = if field == 'assignee_id'
          Member.where(:id.in => FixTicketPolicy.new(member).scope.distinct(:assignee_ids))
        else
          Member.where(status: 'activeMember', :expirationTime.gt => Time.current.to_i * 1000)
        end
        members.any_of({ firstname: /#{term}/i }, { lastname: /#{term}/i }).limit(100).map { |m| option(m.fullname, m.id) }
      else []
      end
      { options: rows }
    end
    def yes_no(id, label, value = false)
      input(id, label, value: value.to_s, options: [option('No', 'false'), option('Yes', 'true')])
    end
    def modal(callback, blocks, metadata = {}, submit: 'Save')
      ticket_id = metadata[:id] || metadata['id']
      blocks = [text_block("Ticket ##{ticket_id.to_s.delete_prefix('#')}")] + blocks if ticket_id
      view = { type: 'modal', callback_id: callback, title: plain('Fix tickets'), close: plain('Close'),
        private_metadata: metadata.to_json, blocks: blocks }
      view[:submit] = plain(submit) if submit
      view
    end
    def channel_shop(member, payload)
      channel_id = payload['channel_id'] || payload.dig('channel', 'id')
      name = (payload['channel_name'] || payload.dig('channel', 'name')).to_s.delete_prefix('#')
      channels = [channel_id.presence, name.presence, name.present? ? "##{name}" : nil].compact
      FixTicketService.catalog_shops(member).where(:slack_channel.in => channels).first if channels.any?
    end
    def command_view(member, text, shop: nil)
      command = text.split.first
      query = { 'mode' => %w[all mine assigned queue public].include?(command) ? command : 'all' }
      query['shop_id'] = shop.id.to_s if shop
      return new_view(member, query) if command == 'new'
      return detail(member, command, query) if command.to_s.match?(/\A#?[1-9][0-9]*\z/) || BSON::ObjectId.legal?(command.to_s)
      list(member, query, ephemeral: command == 'show')
    end
    def photo_inputs
      [text_block('Photos and notes may appear in the central Slack channel, even for people without ticket access. Faces, name tags and text can identify you.'),
        { type: 'input', block_id: 'photos', label: plain('Photos (optional)'),
          hint: plain('Up to three JPEG or PNG photos in total, 10 MiB and 25 megapixels each.'),
          optional: true, element: { type: 'file_input', action_id: 'photos', filetypes: %w[jpg jpeg png], max_files: FixTicketPhotos::LIMIT } }]
    end
    def checkboxes(id, label, hint, choices, selected = [])
      block = input(id, label, options: choices.map { |key, name| option(name, key) }, optional: true, multi: true, value: selected)
      block[:element][:type] = 'checkboxes'
      block[:hint] = plain(hint)
      block
    end
    def draft_inputs(draft)
      blocks = []
      if draft['photos'].any?
        blocks << checkboxes('original_photos', 'Photos from the original message',
          'Uncheck any you want to omit or replace. Choose up to three including new uploads.',
          draft['photos'], draft['photos'].keys.first(FixTicketPhotos::LIMIT))
      end
      if draft['links'].any?
        blocks << checkboxes('file_links', 'Slack file links (optional)',
          'People with Slack access may see who uploaded these files. Leave links unchecked to keep these details out of the ticket.',
          draft['links'].transform_values { |link| link['label'] })
        blocks << checkboxes('link_privacy', 'Link privacy', 'Required for anonymous reports that include Slack file links.',
          { 'acknowledged' => 'I understand these links may reveal who uploaded the files.' })
      end
      blocks
    end
    def new_view(member, query = {}, draft = nil)
      FixTicketService.capacity!(member)
      shops = AvailableShopCache.fetch
      selected_shop = shops.find { |shop| shop.id == query['shop_id'].to_s }
      shop_options = [option('No Shop Selected', 'none')] + shops.map { |shop| option(shop.name, shop.id) }
      shop_input = input('shop_id', 'Shop (optional)', value: selected_shop&.id || 'none', optional: true, options: shop_options)
      shop_input[:hint] = plain('Choose a non-hidden shop, or No Shop Selected. A matching channel shop is selected automatically.')
      # Slack caps each option list at 100; keep every shop available in larger catalogs.
      if shop_options.length > 100
        shop_input[:element].delete(:options)
        shop_input[:element][:option_groups] = shop_options.each_slice(100).with_index.map do |options, index|
          { label: plain("Shops #{index + 1}"), options: options }
        end
      end
      blocks = [text_block('Donation Offers show your identity by default. Other categories hide it. Choose an identity preference below. Text may identify you.'),
        *Array(draft&.dig('warnings')).map { |warning| text_block(warning) },
        input('title', 'Title'), input('description', 'Description', multi: true, value: draft&.dig('description')),
        input('show_identity', 'Identity preference', optional: true, options: [option('Use category default', 'default'), option('Show my identity', 'true'), option('Hide my identity', 'false')]),
        input('category', 'Category', options: FixTicket::CATEGORIES.map { |v| option(v.tr('_', ' ').capitalize, v) }),
        *(draft ? draft_inputs(draft) : []), *photo_inputs,
        shop_input,
        external('tool_id', 'Tool (optional; selects its shop)'),
        input('uncatalogued_tool', 'Uncatalogued tool name', optional: true),
        input('priority', 'Priority (1 highest; shifts your existing priorities)', optional: true, options: (1..10).map { |n| option(n, n) }),
        yes_no('i_broke_it', 'I broke it'), yes_no('i_can_fix_it', 'I can fix it!'),
        yes_no('public_read_only', 'Public read-only: current members can read all notes')]
      metadata = draft ? { token: draft['token'] } : { submission_key: SecureRandom.uuid, query: query }
      modal(draft ? 'fix_forward' : 'fix_new', blocks, metadata, submit: 'Submit report')
    end
    def list(member, query, ephemeral: false)
      query = query.stringify_keys.merge('page_size' => 10)
      result = FixTicketQuery.call(member, query)
      shop = FixTicketService.catalog_shops(member).where(id: query['shop_id']).first if query['shop_id'].present? && query['shop_id'] != 'none'
      heading = "#{shop ? "Tickets in #{shop.name}:" : 'Tickets:'} #{result[:total]} · page #{result[:page] + 1}"
      blocks = [text_block(heading),
        { type: 'actions', elements: [button('New report', 'new', query), button('Filters / sort', 'filters', query)] }]
      result[:tickets].each do |t|
        blocks << text_block("##{t[:id]}: #{t[:title]} · #{t[:status]} · Priority #{t[:priority] || '—'}\nCreated #{t[:createdAt]} · Updated #{t[:updatedAt]}")
        blocks << { type: 'actions', elements: [button('View ticket', 'view', { id: t[:id], query: query })] }
      end
      pages = []
      page_action = ephemeral ? 'show_page' : 'page'
      pages << button('Previous', page_action, query.merge('page' => result[:page] - 1)) if result[:page] > 0
      pages << button('Next', page_action, query.merge('page' => result[:page] + 1)) if (result[:page] + 1) * 10 < result[:total]
      blocks << { type: 'actions', elements: pages } if pages.any?
      return { response_type: 'ephemeral', text: FixTicketDelivery.escape(heading), blocks: blocks } if ephemeral
      modal('fix_list', blocks, query, submit: nil)
    end
    def button(label, action, data = {})
      { type: 'button', text: plain(label), action_id: "fix_#{action}", value: data.to_json }
    end
    def filters(query, member)
      tool = FixTicketService.catalog_tools(member).where(id: query['tool_id']).first if query['tool_id'].present?
      assignee = Member.where(id: query['assignee_id']).first if query['assignee_id'].present?
      modal('fix_filters', [
        input('mode', 'List', value: query['mode'] || 'all', options: %w[all mine assigned queue public].map { |v| option(v, v) }),
        external('shop_id', 'Shop (clear for all)', selected: query['shop_id'].present? ? [option(query['shop_id'] == 'none' ? 'No shop' : FixTicketService.catalog_shops(member).where(id: query['shop_id']).first&.name || 'Unavailable shop', query['shop_id'])] : []),
        input('priority', 'Priority', value: query['priority'], options: [option('All priorities', 'all'), option('Unprioritized', 'none')] + (1..10).map { |n| option(n, n) }),
        input('statuses', 'Statuses', value: query['statuses'] || FixTicket::ACTIVE, multi: true, options: FixTicket::STATUSES.map { |v| option(v.tr('_', ' '), v) }),
        input('category', 'Category', optional: true, value: query['category'], options: [option('All categories', 'all')] + FixTicket::CATEGORIES.map { |v| option(v, v) }),
        input('confirmation', 'Confirmation', optional: true, value: query['confirmation'], options: [option('All confirmations', 'all')] + FixTicket::CONFIRMATIONS.map { |v| option(v.tr('_', ' '), v) }),
        external('tool_id', 'Tool', selected: query['tool_id'].present? ? [option(tool ? "#{tool.shop&.name}: #{tool.name}" : 'Former tool', query['tool_id'])] : []),
        external('assignee_id', 'Assignee', selected: query['assignee_id'].present? ? [option(assignee&.fullname || 'Former member', query['assignee_id'])] : []),
        input('sort', 'Sort by', value: query['sort'] || 'priority', options: %w[priority created_at updated_at].map { |v| option(v.tr('_', ' '), v) }),
        input('direction', 'Direction', value: query['direction'] || 'asc', options: [option('Ascending', 'asc'), option('Descending', 'desc')])
      ], query, submit: 'Apply')
    end
    def event_block(event)
      actor = event[:actor]
      counts = Array(event[:photos]).map { |photo| photo[:status] }.tally
      saved = counts.fetch('ready', 0) + counts.fetch('unavailable', 0)
      if event[:kind] == 'slack_photo' && saved.positive?
        actor = "#{actor} added #{saved == 1 ? 'a photo' : "#{saved} photos"}"
      end
      lines = ["#{actor} · #{event[:createdAt]}"]
      if counts.any?
        summary = counts.map { |status, count| "#{count} #{status}" }.join(', ')
        lines << "Photos in the portal · #{summary}"
        event[:photos].each_with_index do |photo, index|
          lines << "Photo #{index + 1} failed to upload. #{photo[:failureReason]}" if photo[:failureReason]
        end
      end
      lines << "Slack file links in the portal · #{event[:fileLinks].size}" if event[:fileLinks].present?
      unless event[:kind] == 'slack_photo' && saved.zero?
        lines << (event[:note].presence || (event[:kind] if lines.one?))
      end
      text_block(lines.compact.join("\n"))
    end
    def detail(member, id, query = {})
      ticket = FixTicket.where(id: FixTicketId.mongoize(id)).first
      raise Error::NotFound.new unless ticket
      id = ticket.id.to_s
      t = FixTicketPresenter.ticket(ticket, member, detail: true)
      blocks = [text_block("##{t[:id]}: #{t[:title]}\n#{t[:description]}\n#{t[:status]} · #{t[:confirmation]} · Priority #{t[:priority] || '—'}\n#{t[:outOfService] ? 'Tool out of service' : ''}\nCreated #{t[:createdAt]} · Updated #{t[:updatedAt]}"),
        text_block("Assignees: #{t[:assignees].map { |a| a[:name] }.join(', ')}\n#{ShortUrl.base_url}/fix-tickets/#{id}")]
      blocks << text_block("Submitter: #{t[:reporter][:name]}") if t[:reporter]
      blocks << text_block("Bounty: #{ShortUrl.base_url}#{t[:bountyUrl]}") if t[:bountyUrl]
      # The complete ticket history is available in the linked portal.
      t[:events].last(10).each { |event| blocks << event_block(event) }
      if t[:events].any? { |event| event[:photos].present? || event[:fileLinks].present? }
        blocks << { type: 'section', text: { type: 'mrkdwn', text: "<#{FixTicketDelivery.url(ticket)}|View attachments in the portal>" } }
      end
      actions = [button('Back to list', 'page', query.presence || { 'mode' => 'mine' })]
      actions << button('Add note', 'note', { id: id, query: query }) if t[:capabilities][:canAddNote]
      actions << button('Change status', 'status', { id: id, query: query, revision: ticket.revision }) if t[:capabilities][:canChangeStatus]
      actions << button('Assignments', 'assign', { id: id, query: query }) if t[:capabilities][:canManage]
      actions << button('Edit / announcement', 'edit', { id: id, query: query }) if t[:capabilities][:canManage]
      actions << button(t[:outOfService] ? 'Restore tool service' : 'Mark tool out of service', 'outage', { id: id, query: query, out_of_service: !t[:outOfService] }) if t[:toolId] && t[:capabilities][:canManage]
      actions << button('Visibility', 'visibility', { id: id, query: query }) if t[:capabilities][:canManageVisibility]
      actions.each_slice(5) { |group| blocks << { type: 'actions', elements: group } }
      actions = []
      actions << button('Unassign myself', 'unassign', { id: id, query: query }) if t[:capabilities][:canUnassign]
      actions << button('Withdraw', 'withdraw', { id: id, query: query }) if t[:capabilities][:canWithdraw]
      blocks << { type: 'actions', elements: actions } if actions.any?
      modal('fix_detail', blocks, { id: id, query: query }, submit: nil)
    end
    def values(payload)
      (payload.dig('view', 'state', 'values') || {}).except('photos').transform_values do |block|
        value = block.values.first
        value['value'] || value.dig('selected_option', 'value') || value['selected_options']&.map { |o| o['value'] }
      end
    end
    def field_error(field, message)
      { response_action: 'errors', errors: { field => message } }
    end
    def present_view(payload, view)
      if payload.dig('view', 'id')
        Service::SlackConnector.client.views_update(view_id: payload.dig('view', 'id'), view: view)
      else
        Service::SlackConnector.open_modal(payload['trigger_id'], view)
      end
    end
    def interaction(payload)
      member = member!(payload)
      return options(member, payload) if payload['type'] == 'block_suggestion'
      if payload['type'] == 'block_actions'
        action = payload.fetch('actions').first
        return {} unless action['action_id'].to_s.start_with?('fix_') && action['value'].present?
        data = JSON.parse(action['value'])
        type = action['action_id'].delete_prefix('fix_')
        view = case type
        when 'new' then new_view(member, data)
        when 'review_draft'
          new_view(member, {}, FixSlackDraft.fetch!(data['token'], payload, member))
        when 'dismiss_draft'
          FixSlackDraft.close(FixSlackDraft.fetch!(data['token'], payload, member))
          channel, ts = payload.dig('channel', 'id'), payload.dig('message', 'ts')
          if channel.to_s.start_with?('D') && ts.present?
            Service::SlackConnector.update_slack_message(channel, ts, 'Fix ticket invitation dismissed.', resolved_channel: true, blocks: [])
          end
          return {}
        when 'show_page'
          message = list(member, data, ephemeral: true)
          Service::SlackConnector.client.chat_postEphemeral(channel: payload.dig('channel', 'id'), user: payload.dig('user', 'id'),
            text: message[:text], blocks: message[:blocks], parse: 'none', link_names: false)
          return {}
        when 'view' then detail(member, data['id'], data['query'] || {})
        when 'page' then list(member, data)
        when 'filters' then filters(data, member)
        when 'unassign'
          FixTicketService.assign!(id: data['id'], actor: member, unassign_self: true)
          list(member, { 'mode' => 'assigned' })
        when 'withdraw'
          FixTicketService.withdraw!(id: data['id'], actor: member)
          detail(member, data['id'], data['query'] || {})
        when 'outage'
          ticket = FixTicket.find(data['id'])
          raise Error::Forbidden.new unless FixTicketPolicy.new(member, ticket).staff? && ticket.tool
          ToolAvailabilityService.set!(tool: ticket.tool, actor: member, value: data['out_of_service'])
          detail(member, data['id'], data['query'] || {})
        when 'edit'
          ticket = FixTicket.find(data['id'])
          raise Error::Forbidden.new unless FixTicketPolicy.new(member, ticket).staff?
          modal('fix_edit', [input('title', 'Title', value: ticket.title), input('description', 'Description', value: ticket.description, multi: true),
            input('category', 'Category', value: ticket.category, options: FixTicket::CATEGORIES.map { |v| option(v, v) }),
            external('shop_id', 'Shop', selected: ticket.shop ? [option(ticket.shop.name, ticket.shop_id)] : []),
            external('tool_id', 'Tool', selected: ticket.tool ? [option(ticket.tool.name, ticket.tool_id)] : []),
            input('uncatalogued_tool', 'Uncatalogued tool name', value: ticket.uncatalogued_tool, optional: true),
            input('announcement_note', 'Shop/tool announcement note', value: ticket.announcement_note, optional: true, multi: true),
            yes_no('announce_to_slack', 'Publish designated shop/tool summaries', ticket.announce_to_slack)], data.merge('revision' => ticket.revision))
        when 'note'
          modal('fix_note', [input('note', 'Note (optional with photos)', optional: true, multi: true),
            *photo_inputs, *note_role_inputs(member, data)], data.merge('submission_key' => SecureRandom.uuid))
        when 'status'
          modal('fix_status', [
            input('status', 'Status', options: (FixTicket::STATUSES - ['withdrawn']).map { |v| option(v.tr('_', ' '), v) }),
            input('confirmation', 'Confirmation', optional: true, options: FixTicket::CONFIRMATIONS.map { |v| option(v.tr('_', ' '), v) }),
            input('note', 'Note (required to close/reopen or cannot confirm)', optional: true, multi: true),
            *photo_inputs, *note_role_inputs(member, data, optional: true)], data.merge('submission_key' => SecureRandom.uuid))
        when 'visibility' then modal('fix_visibility', [yes_no('public_read_only', 'Publish full ticket and history to current members')], data)
        when 'assign'
          ticket = FixTicket.find(data['id'])
          raise Error::Forbidden.new unless FixTicketPolicy.new(member, ticket).staff?
          choices = ticket.assignee_ids.map { |id| option(Member.find(id).fullname, id) }
          modal('fix_assign', [external('member_ids', 'Assignees', selected: choices, multi: true)], data)
        end
        present_view(payload, view) if view
        return {}
      end
      return {} unless payload['type'] == 'view_submission'
      submit(payload, member)
    rescue Error::CustomError, Mongoid::Errors::Validations => error
      if payload['type'] == 'view_submission'
        keys = payload.dig('view', 'state', 'values')&.keys || []
        key = if error.message.include?('Respond as') && keys.include?('respond_as')
          'respond_as'
        elsif error.message.match?(/note/i) && keys.include?('note')
          'note'
        elsif error.message.match?(/photo/i) && keys.include?('photos')
          'photos'
        else
          keys.first || 'title'
        end
        field_error(key, error.message.first(150))
      else
        present_view(payload, modal('fix_error', [text_block(error.message)], {}, submit: nil))
        {}
      end
    end

    private

    def submit(payload, member)
      data, form = JSON.parse(payload.dig('view', 'private_metadata') || '{}'), values(payload)
      callback = payload.dig('view', 'callback_id')
      attachments = {}
      if callback == 'fix_forward'
        draft = FixSlackDraft.fetch!(data['token'], payload, member)
        data['submission_key'] = draft['submission_key']
        originals = Array(form.delete('original_photos'))
        links = Array(form.delete('file_links'))
        acknowledged = Array(form.delete('link_privacy')).include?('acknowledged')
        unless (originals - draft['photos'].keys).empty? && (links - draft['links'].keys).empty?
          raise Error::Forbidden.new('The attachment selection is unavailable. Reopen the invitation.')
        end
        named = form['show_identity'] == 'true' || (form['show_identity'] != 'false' && form['category'] == 'donation_offer')
        if links.any? && !named && !acknowledged
          return field_error('link_privacy', 'Acknowledge that Slack file links may identify you or remove them.')
        end
        attachments[:file_links] = draft['links'].values_at(*links) if links.any?
      end
      if %w[fix_new fix_forward fix_note fix_status].include?(callback)
        uploads = payload.dig('view', 'state', 'values', 'photos', 'photos', 'files')
        photos = Array(originals) + Array(uploads).map { |file| file['id'] if file.is_a?(Hash) }
        if FixTicketPhotos.validate!([], photos)
          attachments[:slack_files] = photos
          attachments[:slack_source] = data['submission_key'] || payload.dig('view', 'id')
        end
      end
      case callback
      when 'fix_new', 'fix_forward'
        %w[shop_id tool_id].each { |key| form.delete(key) if form[key] == 'none' }
        form['shop_id'] = Tool.find(form['tool_id']).shop_id.to_s if form['tool_id'].present?
        %w[i_broke_it i_can_fix_it public_read_only].each { |key| form[key] = form[key] == 'true' }
        if %w[true false].include?(form['show_identity'])
          form['show_identity'] = form['show_identity'] == 'true'
        else
          form.delete('show_identity')
        end
        ticket = FixTicketService.create!(actor: member, attributes: form.merge('submission_key' => data['submission_key']), **attachments)
        FixSlackDraft.close(draft) if draft
        data['id'] = ticket.id.to_s
      when 'fix_filters'
        return { response_action: 'update', view: list(member, form.reject { |_, v| v == 'all' }.merge('page' => 0)) }
      when 'fix_edit'
        %w[shop_id tool_id].each { |key| form[key] = nil if form[key] == 'none' }
        form['announce_to_slack'] = form['announce_to_slack'] == 'true'
        FixTicketService.update!(id: data['id'], actor: member, attributes: form.merge('revision' => data['revision']))
      when 'fix_note'
        return field_error('note', 'Write a note or attach a photo.') if form['note'].blank? && attachments.empty?
        FixTicketService.note!(id: data['id'], actor: member, note: form['note'], respond_as: form['respond_as'], **attachments)
      when 'fix_status'
        FixTicketService.update!(id: data['id'], actor: member, attributes: form.compact.merge('revision' => data['revision']), **attachments)
      when 'fix_visibility' then FixTicketService.update!(id: data['id'], actor: member, attributes: { public_read_only: form['public_read_only'] == 'true' })
      when 'fix_assign' then FixTicketService.assign!(id: data['id'], actor: member, member_ids: form['member_ids'])
      end
      { response_action: 'update', view: detail(member, data['id'], data['query'] || {}) }
    end
  end
end
