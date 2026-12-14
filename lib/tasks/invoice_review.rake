desc "This task is called by the Heroku scheduler add-on and reviews invoice statuses."
task :invoice_review => :environment do
  channel = ::Service::SlackConnector.treasurer_channel
  should_run = Rails.env.production? ? !!Date.today.sunday? : true

  # Only run this task on Sundays
  if should_run
    begin
      messages = Service::InvoiceReviewReport.new.lines
      ::Service::SlackConnector.send_slack_messages(messages, channel)
    rescue => e
      error = "#{e.message}\n#{e.backtrace.inspect}"
      ::Service::SlackConnector.send_slack_message(error, ::Service::SlackConnector.logs_channel)
      raise e
    end
  end
end
