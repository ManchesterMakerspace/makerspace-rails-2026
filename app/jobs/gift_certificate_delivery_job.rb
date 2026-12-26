class GiftCertificateDeliveryJob < ApplicationJob
  def perform(number)
    gift = GiftCertificate.find(number)
    return unless gift
    gift.delivery_events.each do |event|
      deliver_once(number, event)
    end
  end

  private

  def deliver_once(number, event)
    # A single claim protects simultaneous workers. Leave ambiguous sends
    # visible for manual review instead of blindly sending the same mail twice.
    claimed = GiftCertificate.collection.find_one_and_update(
      { _id: number, delivery_events: event },
      { '$pull' => { delivery_events: event }, '$set' => { "sending.#{event}" => Time.current } })
    return unless claimed
    gift = GiftCertificate.find(number)
    sending = false
    case event
    when 'ready'
      if gift.available?
        # Validate the actual printable before announcing it. Keep the PDF
        # in memory only, and render the same secret on each private download.
        GiftCertificates::Printable.new(gift).render
        mail = BillingMailer.gift_ready(gift.id)
        mail.message
        sending = true
        mail.deliver_now
      elsif gift.status == 'refund_requested'
        return retry_delivery(number, event)
      end
    when 'receipt', 'refund_request', 'refund_receipt'
      action = { 'receipt' => :receipt, 'refund_request' => :refund_requested, 'refund_receipt' => :refund }.fetch(event)
      mail = BillingMailer.public_send(action, gift.purchaser.email, gift.transaction_id, gift.invoice_id.to_s)
      mail.message
      sending = true
      mail.deliver_now
    when 'refund_alert'
      sending = true
      Service::SlackConnector.send_slack_message(
        "Refund requested for gift certificate ##{number}. <#{Rails.configuration.x.app_base_url}/billing/gift-certificates|Review gift>",
        Service::SlackConnector.members_relations_channel)
    when 'purchase', 'redemption'
      message = "Gift certificate ##{gift.id} • #{event} successful • #{gift.months} #{'month'.pluralize(gift.months)}"
      sending = true
      Service::SlackConnector.send_slack_message(message, ENV['GIFT_CERTIFICATE_SLACK_CHANNEL'].presence || 'interface-log',
        client_msg_id: Digest::UUID.uuid_v5(Digest::UUID::URL_NAMESPACE, "gift:#{number}:#{event}"))
    end
    GiftCertificate.collection.find(_id: number).update_one('$unset' => { "sending.#{event}" => 1 })
  rescue StandardError => error
    Rails.logger.error("Gift delivery failed id=#{number} event=#{event} uncertain=#{!!sending} error=#{error.class}")
    # A timeout or failed acknowledgment after dispatch may have delivered
    # the notification. Leave its sending marker for operator reconciliation.
    retry_delivery(number, event) if claimed && !sending
  end

  def retry_delivery(number, event)
    GiftCertificate.collection.find(_id: number).update_one(
      '$unset' => { "sending.#{event}" => 1 }, '$addToSet' => { delivery_events: event })
  end
end
