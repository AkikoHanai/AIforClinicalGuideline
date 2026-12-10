"""GL作成ポータルの AWS 構成(CDK)。
  Cognito(招待制のログイン、役割のグループ) / DynamoDB(1テーブル) / Lambda + API Gateway HTTP API(JWT認可)
  S3 + CloudFront(画面) / 画面の設定(config.js)は展開時に自動で書く
テーブルと利用者プールは、スタックを消しても残す(RemovalPolicy.RETAIN)。
"""
import os
import aws_cdk as cdk
from aws_cdk import (Duration, RemovalPolicy, Stack, aws_apigatewayv2 as apigw, aws_apigatewayv2_authorizers as authz, aws_apigatewayv2_integrations as integ,
                     aws_cloudfront as cf, aws_cloudfront_origins as origins, aws_cognito as cognito, aws_dynamodb as ddb, aws_events as events, aws_events_targets as targets, aws_iam as iam, aws_lambda as lam,
                     aws_logs as logs, aws_s3 as s3, aws_s3_deployment as s3deploy)
from constructs import Construct

HERE = os.path.dirname(os.path.abspath(__file__))
API_DIR = os.path.join(HERE, "..", "api")
WEB_DIR = os.path.join(HERE, "..", "web")
GROUPS = ["統括委員会", "事務局", "SR委員長", "作成グループ", "SR委員", "総説執筆者", "外部評価委員"]


class PortalStack(Stack):
    def __init__(self, scope: Construct, cid: str, **kw):
        super().__init__(scope, cid, **kw)
        name = "jascc-gl-portal"

        table = ddb.Table(self, "Table", table_name=name, partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
                          sort_key=ddb.Attribute(name="sk", type=ddb.AttributeType.STRING), billing_mode=ddb.BillingMode.PAY_PER_REQUEST,
                          point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(point_in_time_recovery_enabled=True),
                          removal_policy=RemovalPolicy.RETAIN)

        bucket = s3.Bucket(self, "Web", block_public_access=s3.BlockPublicAccess.BLOCK_ALL, encryption=s3.BucketEncryption.S3_MANAGED,
                           removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True)
        dist = cf.Distribution(self, "Cdn", default_behavior=cf.BehaviorOptions(origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                                                                                 viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS),
                               default_root_object="index.html", price_class=cf.PriceClass.PRICE_CLASS_200,
                               error_responses=[cf.ErrorResponse(http_status=403, response_http_status=200, response_page_path="/index.html", ttl=Duration.seconds(0)),
                                                cf.ErrorResponse(http_status=404, response_http_status=200, response_page_path="/index.html", ttl=Duration.seconds(0))])
        site = f"https://{dist.distribution_domain_name}"
        local = "http://localhost:8000"

        pool = cognito.UserPool(self, "Users", user_pool_name=name, self_sign_up_enabled=True, sign_in_aliases=cognito.SignInAliases(email=True),
                                auto_verify=cognito.AutoVerifiedAttrs(email=True), standard_attributes=cognito.StandardAttributes(email=cognito.StandardAttribute(required=True, mutable=True)),
                                mfa=cognito.Mfa.OPTIONAL, mfa_second_factor=cognito.MfaSecondFactor(sms=False, otp=True),
                                password_policy=cognito.PasswordPolicy(min_length=12, require_lowercase=True, require_uppercase=True, require_digits=True, require_symbols=False),
                                account_recovery=cognito.AccountRecovery.EMAIL_ONLY, removal_policy=RemovalPolicy.RETAIN,
                                user_invitation=cognito.UserInvitationConfig(
                                    email_subject="【JASCC】がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版 作成ポータルのご案内",
                                    email_body=("委員各位<br><br>日本がんサポーティブケア学会 がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版の作成にあたり、"
                                                "作業用のポータル(ウェブサイト)をご用意しました。下記の情報でログインしてください。<br><br>"
                                                "ポータル: " + site + "<br>ユーザー名: {username}<br>仮パスワード: {####}<br><br>"
                                                "初回ログイン時に、パスワードの変更を求められます。操作の手順は、ログイン後の画面に表示されます。"
                                                "ご不明な点は、本メールへの返信ではなく、事務局までご連絡ください。<br><br>"
                                                "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版 統括委員会<br>委員長 華井明子(千葉大学)")))
        for g in GROUPS:
            cognito.CfnUserPoolGroup(self, f"Group{GROUPS.index(g)}", user_pool_id=pool.user_pool_id, group_name=g)
        domain = pool.add_domain("Domain", cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"{name}-{cdk.Fn.select(0, cdk.Fn.split('-', cdk.Fn.select(2, cdk.Fn.split('/', self.stack_id))))}"))

        papers = s3.Bucket(self, "Papers", bucket_name=f"{name}-papers-{self.account}", block_public_access=s3.BlockPublicAccess.BLOCK_ALL, encryption=s3.BucketEncryption.S3_MANAGED,
                           versioned=True, enforce_ssl=True, removal_policy=RemovalPolicy.RETAIN,
                           cors=[s3.CorsRule(allowed_methods=[s3.HttpMethods.PUT, s3.HttpMethods.GET], allowed_origins=[site, local], allowed_headers=["*"], max_age=3600)])   # ブラウザからの受け渡しは、ポータルの画面からだけ


        client = pool.add_client("WebClient", generate_secret=False, auth_flows=cognito.AuthFlow(user_password=True, user_srp=True),
                                 o_auth=cognito.OAuthSettings(flows=cognito.OAuthFlows(authorization_code_grant=True),
                                                              scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
                                                              callback_urls=[site + "/", local + "/"], logout_urls=[site + "/", local + "/"]),
                                 prevent_user_existence_errors=True, id_token_validity=Duration.hours(8), access_token_validity=Duration.hours(8), refresh_token_validity=Duration.days(7))

        fn = lam.Function(self, "Api", runtime=lam.Runtime.PYTHON_3_12, handler="handler.handler", code=lam.Code.from_asset(API_DIR), timeout=Duration.seconds(900), memory_size=1024,   # 900秒: 委員の操作の後の、書類の用意(1回の呼び出しで、3回分まで進める)。設定の呼び出し(1回分)は、300秒より短い
                          environment={"TABLE_NAME": table.table_name, "USER_POOL_ID": pool.user_pool_id, "PAPERS_BUCKET": papers.bucket_name,
                                       "BEDROCK_MODEL_ID": os.environ.get("BEDROCK_MODEL_ID", "")},   # 空のときは、setup_portal.sh が確かめてポータルに記録したモデルを使う
                          log_retention=logs.RetentionDays.ONE_YEAR)
        table.grant_read_write_data(fn)
        papers.grant_read_write(fn)
        fn.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel", "bedrock:Converse", "bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"], resources=["*"]))   # 一覧の 2つは、呼べるモデルの ID を、AWS の一覧から取るため
        fn.add_to_role_policy(iam.PolicyStatement(actions=["lambda:InvokeFunction"], resources=[f"arn:aws:lambda:{self.region}:{self.account}:function:*"]))
        fn.add_to_role_policy(iam.PolicyStatement(actions=["cognito-idp:AdminCreateUser", "cognito-idp:AdminAddUserToGroup", "cognito-idp:AdminRemoveUserFromGroup", "cognito-idp:AdminListGroupsForUser", "cognito-idp:AdminGetUser"],
                                                  resources=[pool.user_pool_arn]))
        # メールの通知(統括委員長の決定 2026-12-10): ポータルが、委員に、協議の依頼・投票の開始・新しい作業を、メールで知らせる(Amazon SES)。1時間ごとに、新しい依頼がある委員にだけ、まとめて 1通
        fn.add_environment("SITE_URL", site)
        fn.add_to_role_policy(iam.PolicyStatement(actions=["ses:SendEmail", "ses:SendRawEmail"], resources=["*"]))
        events.Rule(self, "NotifyHourly", schedule=events.Schedule.rate(Duration.hours(1)), targets=[targets.LambdaFunction(fn, event=events.RuleTargetInput.from_object({"task": "notify"}), retry_attempts=0)])

        api = apigw.HttpApi(self, "HttpApi", api_name=name,
                            cors_preflight=apigw.CorsPreflightOptions(allow_origins=[site, local], allow_methods=[apigw.CorsHttpMethod.ANY], allow_headers=["Authorization", "Content-Type"], max_age=Duration.hours(1)))
        auth = authz.HttpJwtAuthorizer("Jwt", f"https://cognito-idp.{self.region}.amazonaws.com/{pool.user_pool_id}", jwt_audience=[client.user_pool_client_id])
        # メソッドを明示する(ANY にしない)。ANY は OPTIONS にも認可が掛かり、ブラウザの CORS の事前確認が 401 で止まって「Failed to fetch」になる。
        # OPTIONS のルートがなければ、API Gateway が上の cors_preflight の設定で、事前確認に自動で応答する
        api.add_routes(path="/{proxy+}", methods=[apigw.HttpMethod.GET, apigw.HttpMethod.POST, apigw.HttpMethod.PUT, apigw.HttpMethod.DELETE, apigw.HttpMethod.PATCH],
                       integration=integ.HttpLambdaIntegration("Lambda", fn), authorizer=auth)

        config = cdk.Fn.join("", ["window.PORTAL_CONFIG=", cdk.Fn.join("", ['{"region":"', self.region, '","userPoolId":"', pool.user_pool_id, '","clientId":"', client.user_pool_client_id,
                                                                           '","domain":"', domain.domain_name, '","apiUrl":"', api.api_endpoint, '"}']), ";"])
        # 画面のファイルは、ブラウザに、毎回、最新かどうかを確かめさせる(no-cache)。展開の後に、古い画面のファイルが使われ続けないようにする
        s3deploy.BucketDeployment(self, "Deploy", destination_bucket=bucket, distribution=dist, distribution_paths=["/*"], cache_control=[s3deploy.CacheControl.no_cache()],
                                  sources=[s3deploy.Source.asset(WEB_DIR, exclude=["config.js"]), s3deploy.Source.data("config.js", config)])

        for k, v in {"SiteUrl": site, "ApiUrl": api.api_endpoint, "UserPoolId": pool.user_pool_id, "ClientId": client.user_pool_client_id,
                     "CognitoDomain": f"{domain.domain_name}.auth.{self.region}.amazoncognito.com", "TableName": table.table_name, "PapersBucket": papers.bucket_name}.items():
            cdk.CfnOutput(self, k, value=v)
