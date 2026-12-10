class ReservationAttendanceReceipt
  include Mongoid::Document

  # Written in the same transaction as all bookings in the confirmed scan.
  field :result, type: Hash
  field :calendar_targets, type: Hash, default: {}
  field :expires_at, type: Time
  index({ expires_at: 1 }, expire_after_seconds: 0)

  def self.retry_pending!
    where(expires_at: nil).each(&:deliver_release_updates)
  end

  def deliver_release_updates
    return if calendar_targets.empty?
    # Confirmation replay and cron may reach the same receipt simultaneously.
    ReservationService.with_shop_locks(["member-attendance-receipt-#{id}"]) do
      reload
      calendar_targets.each do |reservation_id, targets|
        reservation = Reservation.find(reservation_id)
        previous = targets.map { |shop, date| [shop, Date.iso8601(date)] }
        ReservationService.enqueue_external_syncs(reservation, previous_canvas_targets: previous, ensure_queued: true) if reservation
      end
      set(calendar_targets: {}, expires_at: 1.day.from_now)
    end
  rescue StandardError => error
    # The booking and receipt have committed. Retain the work for recovery
    # and let the waiting member see the successful departure immediately.
    Rails.logger.error("[ReservationAttendanceSync] receipt=#{id} #{error.class}; retry pending")
  end
end
