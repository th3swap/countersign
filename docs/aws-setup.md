# Connect Countersign to Partner Central

You need a company registered in AWS Partner Central on the AWS console, and an AWS account linked to it.

## 1. Allow the sandbox only

Create a role or user with this policy. It lets the agent and Countersign work in the Sandbox catalog and nowhere else. The actions come from AWS's [sandbox guide](https://docs.aws.amazon.com/partner-central/latest/developer-guide/testing-sandbox.html), cut down to what this tool uses.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "partnercentral:ListOpportunities",
        "partnercentral:GetOpportunity",
        "partnercentral:CreateOpportunity",
        "partnercentral:UpdateOpportunity",
        "partnercentral:ListSolutions",
        "partnercentral:AssociateOpportunity"
      ],
      "Resource": "*",
      "Condition": { "StringEquals": { "partnercentral:Catalog": "Sandbox" } }
    }
  ]
}
```

If the agent asks for an action that is missing here, add that one action and keep the condition.

## 2. Check the connection

```bash
aws configure            # paste the access key of that role or user yourself
countersign doctor
```

Each line says `ok` or `FIX` with what to do.

## 3. Make a test opportunity

```bash
aws partnercentral-selling create-opportunity --region us-east-1 --catalog Sandbox \
  --client-token "$(date +%s)" --origin "Partner Referral" \
  --customer '{"Account":{"CompanyName":"Fennick Retail Group","Industry":"Retail","WebsiteUrl":"https://fennick.example.com","Address":{"CountryCode":"GB","City":"Leeds","PostalCode":"LS1 4DY"}}}' \
  --life-cycle '{"Stage":"Qualified","TargetCloseDate":"2027-02-28","NextSteps":"Pricing call"}' \
  --primary-needs-from-aws "Co-Sell - Technical Consultation" --opportunity-type "Net New Business" \
  --project '{"Title":"Stock forecasting on AWS","CustomerBusinessProblem":"Stock forecasts take nine hours each night, so stores order from numbers that are a day late.","CustomerUseCase":"Database","DeliveryModels":["Professional Services"],"ExpectedCustomerSpend":[{"Amount":"20000","CurrencyCode":"USD","Frequency":"Monthly","TargetCompany":"AWS"}]}'
```

The sandbox lets you set the review status yourself, so you can test the locks: send an update with `LifeCycle.ReviewStatus` set to `Approved` or `Action Required`.

## 4. Ask for a change

Save your notes as `call.txt`, then:

```bash
countersign ask "Update this opportunity from the call notes" --notes call.txt --opportunity O1234567
countersign serve
```

## 5. Going live

Pass `--catalog AWS`, and use a policy whose condition names `AWS`. Keep a separate `--home` folder, so that test and live records never mix.
