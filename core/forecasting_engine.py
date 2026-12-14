from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression

ROOT = Path(__file__).resolve().parents[1]

HISTORY = ROOT / "historical_data"
OUTPUT = ROOT / "forecasting_output"

FORECAST_MONTHS = 6

SERVICES = {
    "AWS Lambda": HISTORY / "aws" / "lambda",
    "AWS EC2": HISTORY / "aws" / "ec2",
    "Azure Functions": HISTORY / "azure" / "functions",
    "Azure Virtual Machines": HISTORY / "azure" / "vm",
    "Google Cloud Run": HISTORY / "google" / "cloud_run",
    "Google Compute Engine": HISTORY / "google" / "compute_engine",
}

DATE_COLUMNS = [
    "date",
    "effective_begin",
    "effectiveStartDate",
    "effective_date",
    "effectiveDate",
    "snapshot_date",
    "snapshotDate",
    "retrieved_at",
    "timestamp",
]

PRICE_COLUMNS = [
    "price_per_unit",
    "price_per_hour",
    "retailPrice",
    "unitPrice",
    "price",
    "hourly_price",
    "cost",
]

GROUP_CANDIDATES = [
    "region",
    "location",
    "armRegionName",
    "usage_type",
    "meterName",
    "service",
    "sku",
    "skuId",
    "instance_type",
    "productName",
    "operating_system",
    "tenancy",
    "pricing_model",
    "pricingModel",
    "tier",
    "unit",
    "unitOfMeasure",
    "currency",
    "currencyCode",
]


def find_column(dataframe, candidates):

    lookup = {
        column.lower(): column
        for column in dataframe.columns
    }

    for candidate in candidates:

        if candidate.lower() in lookup:
            return lookup[candidate.lower()]

    return None


def read_csv_safely(file_path):

    try:
        return pd.read_csv(file_path, low_memory=False)

    except Exception as error:

        print(f"Could not read {file_path}: {error}")

        return None


def discover_csv_files(folder):

    if not folder.exists():
        return []

    if folder == HISTORY / "aws" / "ec2":

        consolidated = folder / "aws_ec2_price_history.csv"

        if consolidated.exists():
            return [consolidated]

    return sorted(folder.rglob("*.csv"))


def detect_dimensions(dataframe):

    return [
        column
        for column in GROUP_CANDIDATES
        if column in dataframe.columns
    ]



def prepare_history(dataframe):

    date_column = find_column(
        dataframe,
        DATE_COLUMNS,
    )

    price_column = find_column(
        dataframe,
        PRICE_COLUMNS,
    )

    if date_column is None or price_column is None:
        return None

    dataframe = dataframe.copy()

    dataframe["_forecast_date"] = pd.to_datetime(
        dataframe[date_column],
        errors="coerce",
        utc=True,
    )

    dataframe["_forecast_price"] = pd.to_numeric(
        dataframe[price_column],
        errors="coerce",
    )

    dataframe = dataframe.dropna(
        subset=[
            "_forecast_date",
            "_forecast_price",
        ]
    )

    dataframe = dataframe[
        dataframe["_forecast_price"] >= 0
    ]

    if dataframe.empty:
        return None

    dataframe["_forecast_month"] = (
        dataframe["_forecast_date"]
        .dt.tz_convert(None)
        .dt.to_period("M")
        .dt.to_timestamp()
    )

    dimensions = detect_dimensions(dataframe)

    group_columns = dimensions + ["_forecast_month"]

    grouped = dataframe.groupby(
        group_columns,
        dropna=False,
        as_index=False,
    )["_forecast_price"].median()

    return grouped, dimensions



def forecast_series(history):

    history = history.sort_values(
        "_forecast_month"
    ).reset_index(drop=True)

    prices = history["_forecast_price"].astype(float).values

    observations = len(prices)

    last_price = float(prices[-1])

    method = "last_value_baseline"

    validation_mae = None

    if observations >= 4:

        split = observations - 2

        train = prices[:split]
        test = prices[split:]

        train_x = np.arange(
            len(train)
        ).reshape(-1, 1)

        test_x = np.arange(
            split,
            observations,
        ).reshape(-1, 1)

        model = LinearRegression()

        model.fit(
            train_x,
            train,
        )

        trend_predictions = model.predict(
            test_x
        )

        trend_mae = float(
            np.mean(
                np.abs(test - trend_predictions)
            )
        )

        baseline_predictions = np.full(
            len(test),
            train[-1],
        )

        baseline_mae = float(
            np.mean(
                np.abs(test - baseline_predictions)
            )
        )

        validation_mae = baseline_mae

        if (
            trend_mae < baseline_mae
            and np.std(prices) > 1e-10
        ):

            method = "linear_regression"

            validation_mae = trend_mae

    # Train the selected model using all available observations.
    if method == "linear_regression":

        x = np.arange(
            observations
        ).reshape(-1, 1)

        final_model = LinearRegression()

        final_model.fit(
            x,
            prices,
        )

        future_x = np.arange(
            observations,
            observations + FORECAST_MONTHS,
        ).reshape(-1, 1)

        predictions = final_model.predict(
            future_x
        )

    else:

        predictions = np.full(
            FORECAST_MONTHS,
            last_price,
        )

    predictions = np.maximum(
        predictions,
        0,
    )

    last_date = history["_forecast_month"].iloc[-1]

    future_dates = pd.date_range(
        start=last_date + pd.offsets.MonthBegin(1),
        periods=FORECAST_MONTHS,
        freq="MS",
    )

    return pd.DataFrame(
        {
            "forecast_month": future_dates,
            "forecast_price": predictions,
            "forecast_method": method,
            "historical_observations": observations,
            "last_known_price": last_price,
            "validation_mae": validation_mae,
        }
    )


def process_service(service_name, folder):

    print(f"\n===== {service_name} =====")

    files = discover_csv_files(folder)

    if not files:

        print("No historical CSV files found.")

        return [], {
            "service": service_name,
            "status": "missing_historical_data",
            "files_found": 0,
            "series_forecasted": 0,
            "forecast_rows": 0,
        }

    service_forecasts = []

    total_series = 0

    total_rows = 0

    usable_files = 0

    snapshot_only_files = 0

    for file_path in files:

        print(f"Reading: {file_path.name}")

        dataframe = read_csv_safely(file_path)

        if dataframe is None:
            continue

        prepared = prepare_history(dataframe)

        if prepared is None:

            print("Could not identify usable date and price columns.")

            continue

        grouped, dimensions = prepared

        usable_files += 1

        date_counts = grouped.groupby(
            dimensions,
            dropna=False,
        )["_forecast_month"].nunique()

        if date_counts.max() < 2:

            snapshot_only_files += 1

            print(
                "Snapshot detected: insufficient historical dates."
            )

            continue

        grouping = dimensions

        if not grouping:
            grouped["_series"] = "all"
            grouping = ["_series"]

        for group_values, series_data in grouped.groupby(
            grouping,
            dropna=False,
        ):

            if not isinstance(group_values, tuple):
                group_values = (group_values,)

            series_data = series_data.sort_values(
                "_forecast_month"
            )

            series_data = series_data.drop_duplicates(
                subset=["_forecast_month"],
                keep="last",
            )

            if len(series_data) < 2:
                continue

            forecast = forecast_series(
                series_data
            )

            forecast["service"] = service_name

            forecast["source_file"] = file_path.name

            for column, value in zip(
                grouping,
                group_values,
            ):

                if column != "_series":
                    forecast[column] = value

            service_forecasts.append(forecast)

            total_series += 1

            total_rows += len(forecast)

    if total_series:

        status = "forecast_generated"

    elif snapshot_only_files:

        status = "snapshot_only"

    else:

        status = "insufficient_historical_data"

    print(f"Status: {status}")

    print(f"Pricing series forecasted: {total_series}")

    return service_forecasts, {
        "service": service_name,
        "status": status,
        "files_found": len(files),
        "usable_files": usable_files,
        "series_forecasted": total_series,
        "forecast_rows": total_rows,
    }


def run_forecasting():

    print("\n============================================")
    print(" ML CLOUD DEPLOYMENT ADVISOR")
    print(" CROSS-CLOUD PRICE FORECASTING")
    print("============================================")

    OUTPUT.mkdir(
        parents=True,
        exist_ok=True,
    )

    all_forecasts = []

    statuses = []

    for service_name, folder in SERVICES.items():

        forecasts, status = process_service(
            service_name,
            folder,
        )

        all_forecasts.extend(forecasts)

        statuses.append(status)



    if all_forecasts:

        combined = pd.concat(
            all_forecasts,
            ignore_index=True,
        )

        combined_path = (
            OUTPUT / "all_cloud_price_forecasts.csv"
        )

        combined.to_csv(
            combined_path,
            index=False,
        )

        for service_name in SERVICES:

            service_data = combined[
                combined["service"] == service_name
            ]

            if service_data.empty:
                continue

            filename = (
                service_name.lower()
                .replace(" ", "_")
                + "_forecast.csv"
            )

            service_data.to_csv(
                OUTPUT / filename,
                index=False,
            )

        print(
            f"\nCombined forecast saved: {combined_path}"
        )

    else:

        print("\nNo historical price forecasts generated.")



    status_dataframe = pd.DataFrame(statuses)

    status_path = (
        OUTPUT / "forecasting_status_report.csv"
    )

    status_dataframe.to_csv(
        status_path,
        index=False,
    )

    print("\n===== CROSS-CLOUD FORECASTING REPORT =====")

    print(
        status_dataframe.to_string(index=False)
    )

    print(
        f"\nStatus report saved: {status_path}"
    )

    print("\nForecasting pipeline completed.")


if __name__ == "__main__":

    run_forecasting()
