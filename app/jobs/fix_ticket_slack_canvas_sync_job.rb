class FixTicketSlackCanvasSyncJob < ApplicationJob
  queue_as :default
  retry_on StandardError, wait: :polynomially_longer, attempts: 5

  # Resolve channel names and read committed ticket state in the worker.
  def self.enqueue_for(ticket_id = nil)
    return unless Service::SlackConnector.message_destination_mode == 'production'
    return if SystemConfig.slack_tickets_channel.blank?

    perform_later(ticket_id&.to_s)
  rescue StandardError => error
    Rails.logger.warn("Open Tickets canvas enqueue failed: #{error.class}")
  end

  def perform(ticket_id = nil)
    Service::FixTicketSlackCanvas.sync!(ticket_id)
  end
end
